"""Phase 1: putting a detachment on the ground: posts, people, shifts, cover identities, and its commander.

Rules only. ``plan`` decides who stands where from the detachment's data and a head count; ``deploy`` writes it.
Deploying again with the same count changes nothing; another count moves only the people whose post changes.
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.civic import institutions
from livingworld.store.minors import is_child
from livingworld.territory import store as garrison
from livingworld.wardens import FACTION, config
from livingworld.wardens import store as S
from livingworld.wardens.config import Detachment as Config, Person, Post

MAX_COUNT = 24


@dataclass(frozen=True)
class Slot:
    person: Person
    post: Post
    start: int
    end: int


def _seats(cfg: Config, count: int) -> list[tuple[Post, int, int]]:
    """One seat per Warden: (post, start hour, end hour). Posts are filled in the data's order: a post with staff 2
    gets a day shift then a night shift; staff 1 gets its day hours. A count below the total leaves the last posts
    short; above it, extra Wardens double the posts in order on their day hours."""
    full: list[tuple[Post, int, int]] = []
    for post in cfg.posts:
        a, b = post.day_hours
        shifts = [(a, b), (b, a)] if post.staff >= 2 else [(a, b)]
        for i in range(post.staff):
            full.append((post, *shifts[i % len(shifts)]))
    by_post = {p.key: [s for s in full if s[0].key == p.key] for p in cfg.posts}
    order: list[tuple[Post, int, int]] = []
    depth = 0   # take each post's first seat, then each post's second seat, ...
    while len(order) < len(full):
        for p in cfg.posts:
            if depth < len(by_post[p.key]):
                order.append(by_post[p.key][depth])
        depth += 1
    extra = [(p, *p.day_hours) for p in cfg.posts] or []
    while len(order) < count and extra:
        order.extend(extra)
    return order[:count]


def plan(cfg: Config, count: int | None = None) -> list[Slot]:
    """Who stands where. ``count`` defaults to the detachment's default; it is capped by the people the game
    plugin provides (enabled ones first, then the spares in order)."""
    n = cfg.default_count if count is None else count
    n = max(0, min(int(n), MAX_COUNT))
    people = [w for w in cfg.wardens if w.enabled] + [w for w in cfg.wardens if not w.enabled]
    seats = _seats(cfg, min(n, len(people)))
    return [Slot(person, post, a, b) for person, (post, a, b) in zip(people, seats)]


@dataclass
class Result:
    det_id: int
    posted: list[str]
    moved: list[str]
    recalled: list[str]
    commander: str | None

    def summary(self) -> str:
        parts = [f"{len(self.posted)} posted"]
        if self.moved:
            parts.append(f"{len(self.moved)} moved")
        if self.recalled:
            parts.append(f"{len(self.recalled)} recalled")
        if self.commander:
            parts.append(f"commander {self.commander}")
        return ", ".join(parts)


def appoint(db, det: S.Detachment, npc_id: int, gt: float, *, set_by: str = "player", reason: str = "") -> bool:
    """Make someone the detachment's commander. The previous one stays posted as a plain Warden (territory's
    one-commander rule). Returns False when they already command it."""
    if det.commander_id == npc_id and garrison.commander(db, det.site_key, FACTION) is not None:
        return False
    garrison.assign(db, det.site_key, npc_id, FACTION, gt, rank="commander", duty="command")
    eid = S.event(db, "commander_appointed", {"detachment": det.key, "commander_id": npc_id}, gt, location=det.area)
    S.add_change(db, det.det_id, "commander", gt, set_by=set_by, commander_id=npc_id, reason=reason, event_id=eid)
    S.set_state(db, npc_id, det.det_id, "available", gt, "player" if set_by == "player" else "rules", "appointed")
    return True


def _wardens_of(db, det: S.Detachment) -> dict[int, garrison.Post]:
    return {p.npc_id: p for p in S.wardens(db, det)}


def deploy(db, key: str, gt: float, count: int | None = None, *, set_by: str = "admin", commander: bool = True) -> Result:
    """Deploy (or redeploy) a detachment: the institution and detachment rows, its commander, each Warden's
    posting, shift and cover identity, and who knows whose secret. Idempotent for the same count."""
    cfg = config.by_key(key)
    if cfg is None:
        raise KeyError(f"no detachment {key!r} in wardens/data/detachments.json")
    inst = institutions.ensure(db, "plains_wardens", "Plains Wardens", "company", gt, hold="Whiterun")
    det = S.ensure_detachment(db, cfg, gt)
    result = Result(det.det_id, [], [], [], None)
    origin = "player" if set_by == "player" else ("admin" if set_by == "admin" else "rules")
    shift_by = "player" if set_by == "player" else ("admin" if set_by == "admin" else "rules")

    cmd_id = S.ensure_person(db, cfg.commander, gt)
    if commander and appoint(db, det, cmd_id, gt, set_by=set_by, reason="detachment deployed"):
        result.commander = cfg.commander.name
    det = S.detachment(db, key)

    slots = plan(cfg, count)
    wanted: dict[int, Slot] = {}
    for s in slots:
        npc_id = S.ensure_person(db, s.person, gt)
        if not is_child(db, npc_id):   # children never take part (a mis-flagged row is skipped, not posted)
            wanted[npc_id] = s
    current = _wardens_of(db, det)
    for npc_id, post in current.items():   # people no longer needed go home
        if npc_id not in wanted:
            garrison.end(db, npc_id, "recalled", gt, note="detachment reduced")
            S.set_shift(db, det.det_id, npc_id, None, 0, 1, gt, set_by=shift_by, reason="recalled")
            S.end_cover(db, npc_id, gt, "recalled")
            S.set_state(db, npc_id, det.det_id, "off_duty", gt, origin, "recalled")
            result.recalled.append(S.name(db, npc_id))
    for npc_id, slot in wanted.items():
        before = current.get(npc_id)
        if garrison.assign(db, det.site_key, npc_id, FACTION, gt, rank="warden", duty=slot.post.key) is not None:
            (result.moved if before is not None else result.posted).append(slot.person.name)
            if before is None:
                S.set_state(db, npc_id, det.det_id, "available", gt, origin, "deployed")
        S.set_shift(db, det.det_id, npc_id, slot.post.key, slot.start, slot.end, gt, set_by=shift_by,
                    reason="deployment plan")
        if cfg.undercover:
            S.establish_cover(db, npc_id, det.det_id, cfg.public_org, cfg.public_role, gt)

    if cfg.undercover:   # the circle of trust: fellow Wardens, the commander, the player
        ids = list(wanted)
        cmd = S.detachment(db, key).commander_id
        pid = S.player_id(db)
        for npc_id in ids:
            for other in ids:
                if other != npc_id:
                    S.learn_cover(db, other, npc_id, "assigned", gt)
            if cmd is not None:
                S.learn_cover(db, cmd, npc_id, "commander", gt)
            if pid is not None:
                S.learn_cover(db, pid, npc_id, "player", gt)
    if result.posted or result.moved or result.recalled:
        S.event(db, "deployed", {"detachment": key, "count": len(wanted), "institution": inst.key}, gt, location=cfg.area)
    return result
