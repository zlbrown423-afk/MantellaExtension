"""Phase 2: the commander's command. Rules only; every outcome is a ``command_decision`` row with its reason.

* **Authority** comes from ``data/authority.json``: a commander acts alone on independent matters, on conditional
  ones only when the conditions hold, and asks the player (``pending_player``) for the rest.
* **The player's orders** carry the player's authority, but the commander is not a machine: she says no when an
  order cannot be carried out (the Warden is unavailable, the post does not exist), pushes back when it would leave
  a post unguarded or runs against her doctrine (the player may insist), and asks what was meant when the order
  is unclear. She always offers the alternative the rules found.
* **Initiative**: when a post has nobody available on it (an injured or missing Warden), the commander moves a
  spare from a doubled post (``change_patrol``, independent).

The model never decides any of this. It only voices it: the commander's prompt lists her recent decisions and
reasons, so she can explain them in her own words.
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.territory import store as garrison
from livingworld.wardens import FACTION, config
from livingworld.wardens import store as S

DOCTRINE_PUSHBACK = 0.25     # how far an order may run against doctrine before the commander objects
RISKY = {"dangerous_raid", "major_operation", "declare_war"}


@dataclass(frozen=True)
class Verdict:
    kind: str
    level: str
    outcome: str          # done | declined | clarify | proposed | pending_player
    reason: str
    alternative: str = ""
    decision_id: int | None = None


def available(db, det: S.Detachment) -> list[int]:
    return [p.npc_id for p in S.wardens(db, det) if S.state_of(db, p.npc_id) == "available"]


def coverage(db, det: S.Detachment, only_available: bool = True) -> dict[str, list[int]]:
    """Who keeps each post (any hours), counting only available Wardens unless told otherwise."""
    cfg = config.by_key(det.key)
    out: dict[str, list[int]] = {p.key: [] for p in cfg.posts} if cfg else {}
    for p in S.wardens(db, det):
        sh = S.shift_of(db, p.npc_id)
        if sh is None or sh.post_key is None:
            continue
        if only_available and S.state_of(db, p.npc_id) != "available":
            continue
        out.setdefault(sh.post_key, []).append(p.npc_id)
    return out


def _record(db, det: S.Detachment, v: Verdict, gt: float, decided_by: str, detail: dict) -> Verdict:
    did = S.decide(db, det.det_id, det.commander_id, v.kind, v.level, v.outcome, gt,
                   reason=v.reason + (f" Instead: {v.alternative}" if v.alternative else ""),
                   decided_by=decided_by, detail=detail)
    return Verdict(v.kind, v.level, v.outcome, v.reason, v.alternative, did)


def judge(db, det: S.Detachment, kind: str, *, risk: float = 0.0, by_player: bool = False,
          insist: bool = False) -> Verdict:
    """Whether the commander may (or will) do ``kind`` now. Nothing is written."""
    rule = config.rules().get(kind)
    if rule is None:
        return Verdict(kind, "player", "clarify", f"no standing rule covers '{kind}'")
    if det.status != "active":
        return Verdict(kind, rule.level, "declined", f"the {det.name} is {det.status}")
    cfg = config.by_key(det.key)
    doctrine = cfg.doctrine if cfg else {}
    n = len(available(db, det))
    if by_player:
        if kind in RISKY:
            need = 4
            if n < need:
                return Verdict(kind, rule.level, "declined", f"only {n} Wardens are fit for duty; a raid needs {need}",
                               "investigate first and wait for reinforcements")
            gap = doctrine.get("caution", 0.5) - doctrine.get("aggression", 0.5)
            if gap > DOCTRINE_PUSHBACK and not insist:
                return Verdict(kind, rule.level, "declined",
                               "it would show the Wardens' hand before there is proof enough",
                               "a quiet investigation first; say you insist and it will be done")
        return Verdict(kind, rule.level, "done", "ordered by the commander of the Plains Wardens")
    if rule.level == "independent":
        return Verdict(kind, rule.level, "done", f"within the commander's authority ({rule.words})")
    if rule.level == "conditional":
        if rule.min_available is not None and n < rule.min_available:
            return Verdict(kind, rule.level, "declined", f"needs {rule.min_available} Wardens fit for duty, has {n}")
        if rule.max_risk is not None and risk > rule.max_risk:
            return Verdict(kind, rule.level, "pending_player", "too risky to decide alone")
        return Verdict(kind, rule.level, "done", f"conditions met ({rule.words})")
    return Verdict(kind, rule.level, "pending_player", f"only the player may authorise this ({rule.words})")


def _find_post(cfg, words: str) -> config.Post | None:
    w = " " + words.lower() + " "
    best = None
    for p in cfg.posts:
        for alias in (p.key.replace("_", " "), p.name.lower(), *p.words):
            if f" {alias} " in w or alias in w and len(alias) > 4:
                if best is None or len(alias) > best[1]:
                    best = (p, len(alias))
    return best[0] if best else None


def assign(db, det: S.Detachment, warden_id: int | None, post_key: str | None, gt: float, *, by: str = "player",
           insist: bool = False, start: int | None = None, end: int | None = None) -> Verdict:
    """Put a Warden on a post. Writes the decision either way; moves the Warden only when it is done."""
    cfg = config.by_key(det.key)
    detail = {"warden_id": warden_id, "post": post_key, "by": by}
    decided_by = "player" if by == "player" else "rules"
    posting = S.posting(db, warden_id) if warden_id is not None else None
    if warden_id is None or posting is None or posting[0].det_id != det.det_id or posting[1].rank == "commander":
        return _record(db, det, Verdict("assign_soldier", "independent", "clarify",
                                        "that is not one of the detachment's Wardens"), gt, decided_by, detail)
    post = cfg.post(post_key) if cfg and post_key else None
    if post is None:
        return _record(db, det, Verdict("assign_soldier", "independent", "clarify", "there is no such post",
                                        "the posts are " + ", ".join(p.name for p in cfg.posts)), gt, decided_by, detail)
    who = S.name(db, warden_id)
    state = S.state_of(db, warden_id)
    if state != "available":
        spare = _spare(db, det, exclude={warden_id})
        return _record(db, det, Verdict("assign_soldier", "independent", "declined",
                                        f"{who} is {state.replace('_', ' ')}",
                                        f"send {S.name(db, spare)}" if spare else ""), gt, decided_by, detail)
    current = S.shift_of(db, warden_id)
    if current is not None and current.post_key == post.key and start is None:
        return _record(db, det, Verdict("assign_soldier", "independent", "done", f"{who} already keeps {post.name}"),
                       gt, decided_by, detail)
    if current is not None and current.post_key and current.post_key != post.key and not insist:
        cover = coverage(db, det)
        old = cfg.post(current.post_key)
        if old is not None and old.staff > 0 and cover.get(old.key, []) == [warden_id]:
            spare = _spare(db, det, exclude={warden_id})
            return _record(db, det, Verdict("assign_soldier", "independent", "declined",
                                            f"moving {who} would leave {old.name} unguarded",
                                            (f"send {S.name(db, spare)} instead" if spare else "wait for reinforcements")
                                            + "; say you insist and it will be done"), gt, decided_by, detail)
    a, b = (start, end) if start is not None and end is not None and start % 24 != end % 24 else post.day_hours
    v = _record(db, det, Verdict("assign_soldier", "independent", "done", f"{who} now keeps {post.name}"), gt,
                decided_by, detail)
    garrison.assign(db, det.site_key, warden_id, FACTION, gt, rank="warden", duty=post.key)
    S.set_shift(db, det.det_id, warden_id, post.key, a, b, gt, set_by="player" if by == "player" else "commander",
                reason=v.reason, decision_id=v.decision_id)
    return v


def _spare(db, det: S.Detachment, exclude: set[int]) -> int | None:
    """An available Warden from the most doubled post, the one whose leaving costs least."""
    cover = coverage(db, det)
    best = None
    for post_key, ids in cover.items():
        for i in ids:
            if i in exclude:
                continue
            if len(ids) > 1 and (best is None or len(ids) > best[0]):
                best = (len(ids), i)
    return best[1] if best else None


def rebalance(db, det: S.Detachment, gt: float) -> list[Verdict]:
    """The commander's own initiative: a staffed post with nobody available gets a spare from a doubled post."""
    cfg = config.by_key(det.key)
    if cfg is None or det.status != "active" or det.commander_id is None:
        return []
    out = []
    for post in cfg.posts:
        if post.staff <= 0 or coverage(db, det).get(post.key):
            continue
        spare = _spare(db, det, exclude=set())
        if spare is None:
            break
        v = judge(db, det, "change_patrol")
        if v.outcome != "done":
            break
        out.append(assign(db, det, spare, post.key, gt, by="commander", insist=True))
    return out


def request(db, det: S.Detachment, kind: str, gt: float, detail: dict | None = None) -> Verdict:
    """The commander asks the player's authority (or acts, if the rules already allow it)."""
    v = judge(db, det, kind, risk=float((detail or {}).get("risk", 0.0)))
    return _record(db, det, v, gt, "rules", detail or {})


def pending(db, det: S.Detachment) -> list:
    rows = db.execute("SELECT * FROM v_command_decision d WHERE d.det_id = ? AND d.outcome = 'pending_player' AND NOT EXISTS"
                      " (SELECT 1 FROM v_command_decision a WHERE a.answers_id = d.decision_id)"
                      " ORDER BY d.game_time, d.decision_id", (det.det_id,)).fetchall()
    return rows


def answer(db, det: S.Detachment, decision_id: int, approve: bool, gt: float) -> int | None:
    row = next((r for r in pending(db, det) if r["decision_id"] == decision_id), None)
    if row is None:
        return None
    return S.decide(db, det.det_id, det.commander_id, row["kind"], row["authority"], "approved" if approve else "denied",
                    gt, reason="the player's answer", decided_by="player", answers=decision_id)
