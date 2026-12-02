"""What the game plugin (LWRiftenWatch.esp) is told at each conversation start: who stands where, and when.

One string per Warden the plugin provides, ``<plugin>|<ref local id>|<post key>|<start hour>|<end hour>``. An empty
post key means "not posted": the plugin disables that actor. The plugin keeps the last list in the save and keeps
time itself between conversations, so the server is never asked mid-shift.
"""
from __future__ import annotations

from livingworld.wardens import config
from livingworld.wardens import store as S

KEY_SHIFTS = "mantella_lw_wardens_shifts"
KEY_POSTS = "mantella_lw_wardens_posts"


def _split_ref(ref_id: str) -> tuple[str, str] | None:
    plugin, _, local = ref_id.partition("|")
    return (plugin, local) if plugin and local else None


def shifts(db, det_key: str = "riften") -> list[str]:
    cfg = config.by_key(det_key)
    if cfg is None:
        return []
    det = S.detachment(db, det_key)
    posted = {p.npc_id for p in S.wardens(db, det)} if det is not None and det.status == "active" else set()
    out = []
    for person in cfg.wardens:
        ref = _split_ref(person.ref_id)
        if ref is None:
            continue
        npc_id = S.find_person(db, person)
        sh = S.shift_of(db, npc_id) if npc_id in posted else None
        if sh is None or sh.post_key is None or S.state_of(db, npc_id) in ("missing", "dead", "suspended"):
            out.append(f"{ref[0]}|{ref[1]}||0|0")
        else:
            out.append(f"{ref[0]}|{ref[1]}|{sh.post_key}|{sh.start_hour}|{sh.end_hour}")
    return out


def keys(db, det_key: str = "riften") -> dict:
    """Nothing is sent before the detachment exists in this save, so an undeployed save leaves the plugin idle."""
    if S.detachment(db, det_key) is None:
        return {}
    cfg = config.by_key(det_key)
    return {KEY_SHIFTS: shifts(db, det_key), KEY_POSTS: [p.key for p in cfg.posts]}
