"""The weekly review: the player's record as an administrator, and what the court does about it. Rules only.

Measures (each -1..1, left out when unknown): how Proventus and the Jarl regard the player, petitions handled on
time, weeks of reserve in the treasury, and Whiterun's townsfolk. Their weighted mean is the score; its band decides:
two commended weeks in a row raise the spending limit; a failing week brings the steward's warning, and failing
again within the warning's time has the Jarl suspend the clerk. A suspended clerk is restored when the Jarl's regard
has recovered and enough days have passed. Officials' views are written as official_stance rows (subject
'player_admin') whenever they move.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import post as POST
from livingworld.governance import treasury as T

SUBJECT = "player_admin"
POSITIONS = ((0.5, "champion"), (0.15, "support"), (-0.15, "wary"), (-0.5, "oppose"))
SCORE_STEP = 0.05


@dataclass(frozen=True)
class Review:
    week: int
    measures: dict
    score: float
    band: str
    limit: int
    actions: list[str]


def _clamp(x: float) -> float:
    return max(-1.0, min(1.0, x))


def band_of(score: float) -> str:
    b = D.authority()["bands"]
    if score >= b["commended"]:
        return "commended"
    if score >= b["sound"]:
        return "sound"
    if score >= b["doubtful"]:
        return "doubtful"
    return "failing"


def position_of(score: float) -> str:
    for limit, name in POSITIONS:
        if score >= limit:
            return name
    return "hostile"


def _treasury_measure(weeks: float) -> float:
    """A healthy reserve is expected, not praised: at most +0.3 (six weeks or more); below two weeks it falls to -1."""
    if weeks >= 6:
        return 0.3
    if weeks >= 2:
        return round(0.3 * (weeks - 2) / 4.0, 3)
    return _clamp(round((weeks - 2) / 2.0, 3))


def on_time(db, player: int, since_gt: float, until_gt: float) -> float | None:
    """Share of petitions settled in the window that the clerk handled (decided or referred) rather than let lapse."""
    rows = db.execute("SELECT d.role FROM v_gov_decision d WHERE d.hold = ? AND d.game_time > ? AND d.game_time <= ?",
                      (D.hold(), since_gt, until_gt)).fetchall()
    referred = db.execute("SELECT COUNT(*) FROM v_petition_change WHERE state = 'referred' AND by_id = ? AND game_time > ?"
                          " AND game_time <= ?", (player, since_gt, until_gt)).fetchone()[0]
    handled = sum(1 for (r,) in rows if r == "player") + referred
    lapsed = sum(1 for (r,) in rows if r == "steward")
    if handled + lapsed == 0:
        return None
    # answering is expected, not praised: all handled = +0.3, every lapse pulls towards -1
    return round(max(-1.0, min(0.3, 1.3 * handled / (handled + lapsed) - 1.0)), 3)


def measures(db, player: int, since_gt: float, until_gt: float) -> dict:
    from livingworld.lordship.reckoning import _community_regard
    public = _community_regard(db, [D.community_key()], player).get(D.community_key()) if D.community_key() else None
    return {"proventus": core.regard(db, core.official_id(db, "steward"), player),
            "jarl": core.regard(db, core.official_id(db, "jarl"), player),
            "on_time": on_time(db, player, since_gt, until_gt),
            "treasury": _treasury_measure(T.reserve_weeks(db, until_gt)),
            "public": public,
            "reserve_weeks": T.reserve_weeks(db, until_gt),
            "trend": None}


def _trend(m: dict, prev) -> float | None:
    """How the Jarl's and the townsfolk's regard moved since last week's review (the clerk's choices show here first;
    a steady level alone does not earn praise). None in the first week."""
    if prev is None:
        return None
    before = json.loads(prev["measures_json"] or "{}")
    moved = [m[k] - before[k] for k in ("jarl", "public") if m.get(k) is not None and before.get(k) is not None]
    if not moved:
        return None
    return round(max(-0.3, min(0.3, 20.0 * sum(moved))), 3)


def score_of(m: dict) -> float:
    w = D.authority()["weights"]
    got = [(w[k], m[k]) for k in w if m.get(k) is not None]
    total = sum(x for x, _ in got)
    return round(_clamp(sum(x * v for x, v in got) / total), 4) if total else 0.0


def _last(db, player: int, n: int = 2) -> list:
    return db.execute("SELECT * FROM v_admin_standing WHERE hold = ? AND player_id = ? ORDER BY week DESC, standing_id DESC"
                      " LIMIT ?", (D.hold(), player, n)).fetchall()


def _recent_event(db, etype: str, since_gt: float) -> float | None:
    r = db.execute("SELECT MAX(game_time) FROM v_visible_event WHERE type = ? AND game_time > ?", (etype, since_gt)).fetchone()
    return r[0] if r and r[0] is not None else None


def _stances(db, m: dict, week: int, gt: float) -> None:
    views = {"steward": [m.get("proventus"), m.get("treasury"), m.get("on_time")],
             "jarl": [m.get("jarl"), m.get("public"), m.get("on_time")]}
    for role, vals in views.items():
        npc = core.official_id(db, role)
        vals = [v for v in vals if v is not None]
        if npc is None or not vals:
            continue
        score = round(_clamp(sum(vals) / len(vals)), 4)
        pos = position_of(score)
        last = db.execute("SELECT position, score FROM v_official_stance_now WHERE npc_id = ? AND subject = ?",
                          (npc, SUBJECT)).fetchone()
        if last is not None and last[0] == pos and abs(last[1] - score) < SCORE_STEP:
            continue
        reasons = [r for r, v in (("the treasury", m.get("treasury")), ("petitions settled on time", m.get("on_time")),
                                  ("the townsfolk", m.get("public"))) if v is not None and abs(v) >= 0.3]
        db.execute("INSERT INTO official_stance (timeline_id, npc_id, official_key, subject, position, score, reasons_json,"
                   " period, game_time) VALUES (?,?,?,?,?,?,?,?,?)",
                   (core.timeline(db), npc, D.officials()[role].key, SUBJECT, pos, score, json.dumps(reasons), week, gt))


def weekly(db, player: int, week: int, gt: float) -> Review | None:
    """Review the week ending at ``gt`` (once per week; None when already reviewed or the player holds no post)."""
    post = POST.post(db, player)
    if post.status not in ("active", "suspended"):
        return None
    if db.execute("SELECT 1 FROM v_admin_standing WHERE hold = ? AND player_id = ? AND week = ?",
                  (D.hold(), player, week)).fetchone():
        return None
    a = D.authority()
    m = measures(db, player, gt - D.week_days(), gt)
    last = _last(db, player, 1)
    m["trend"] = _trend(m, last[0] if last else None)
    score = score_of(m)
    band = band_of(score)
    limit = post.limit
    actions: list[str] = []
    prev = _last(db, player, 1)
    steward = core.official_id(db, "steward")
    jarl = core.official_id(db, "jarl")
    if post.status == "active" and m["reserve_weeks"] < 2:
        core.feel(db, steward, player, {"trust": -0.04, "respect": -0.02}, "the coffers ran low under the clerk", gt)
        core.feel(db, jarl, player, {"trust": -0.02}, "the coffers ran low under the clerk", gt)
        actions.append("the steward blames the clerk for the empty coffers")
    if post.status == "active":
        if band == "commended" and prev and prev[0]["band"] == "commended" and limit < int(a["raised_limit"]):
            limit = int(a["raised_limit"])
            eid = core.event(db, "gov.limit_raised", gt, [player] + ([steward] if steward else []), {"limit": limit})
            core.event(db, "gov.news", gt, [], {"text": f"the steward raised the clerk's spending limit to {limit} gold"})
            core.notice(db, f"Proventus has raised your spending limit to {limit} gold.", gt)
            core.feel(db, steward, player, {"respect": 0.03}, "a clerk who serves well", gt, eid)
            actions.append(f"limit raised to {limit}")
        elif band == "failing":
            warned = _recent_event(db, "gov.warning", gt - float(a["warning_days"]))
            if warned is None:
                core.event(db, "gov.warning", gt, [player] + ([steward] if steward else []), {"score": score})
                core.event(db, "gov.news", gt, [], {"text": "the steward warned the clerk that the court's business is going badly"})
                core.notice(db, "Proventus is displeased with your work as clerk. Another week like this and the Jarl will hear of it.", gt)
                actions.append("warned")
            else:
                POST.set_status(db, player, "suspended", gt, "the Jarl suspended the clerk after the steward's warning went unheeded")
                core.event(db, "gov.news", gt, [], {"text": "the Jarl suspended the Clerk of the Court"})
                core.notice(db, "Jarl Balgruuf has suspended you as Clerk of the Court. The steward decides petitions alone.", gt)
                core.feel(db, jarl, player, {"trust": -0.03}, "suspended as clerk", gt)
                actions.append("suspended")
    elif post.status == "suspended":
        regard = core.regard(db, jarl, player)
        days = gt - (post.since_gt or gt)
        if regard is not None and regard >= float(a["restore_regard"]) and days >= float(a["suspend_min_days"]):
            POST.set_status(db, player, "active", gt, "the Jarl restored the clerk to office")
            core.event(db, "gov.news", gt, [], {"text": "the Jarl restored the Clerk of the Court to office"})
            core.notice(db, "Jarl Balgruuf has restored you as Clerk of the Court.", gt)
            actions.append("restored")
    db.execute("INSERT INTO admin_standing (timeline_id, hold, player_id, week, measures_json, score, band, limit_gold, game_time)"
               " VALUES (?,?,?,?,?,?,?,?,?)", (core.timeline(db), D.hold(), player, week, json.dumps(m), score, band, limit, gt))
    _stances(db, m, week, gt)
    return Review(week, m, score, band, limit, actions)


def latest(db, player: int):
    rows = _last(db, player, 1)
    return rows[0] if rows else None
