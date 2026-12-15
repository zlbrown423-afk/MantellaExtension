"""Test commands said in a conversation ("debug crisis ..."), when MANTELLA_LW_CRISIS_DEBUG allows them. Nobody in
the conversation hears them. They write through the same functions the game's records will use (Milestone 2), so
what they do is what play will do:

* ``debug crisis status``: phase, pressure, the Thalmor's view of you and of Whiterun, prisoners, planned moves;
* ``debug crisis seed`` / ``debug crisis seed day 61``: record the embassy incident (data/embassy_seed.json);
* ``debug crisis negotiate`` | ``concede`` | ``refuse`` | ``threaten`` | ``detain envoy`` | ``release envoy`` |
  ``detain elenwen`` | ``release elenwen`` | ``agree`` | ``killed thalmor`` | ``repelled`` | ``commander captured``
  | ``treated well`` | ``mistreated``: record that decision or happening as if the game reported it;
* ``debug crisis tick``: work the days that have passed now, instead of waiting for the next conversation;
* ``debug crisis capture <name>`` (add ``companion`` for a follower; ``at camp`` to say where): the Thalmor take them;
* ``debug crisis rescue <name>`` | ``fail <name>`` | ``release <name>`` | ``home <name>``;
* ``debug crisis odds <preset>``: what that doctrine would choose in five standard situations (read only).
"""
from __future__ import annotations

import re

from livingworld.crisis import config
from livingworld.crisis import detention as D
from livingworld.crisis import director
from livingworld.crisis import prompts as P
from livingworld.crisis import seed as SEED
from livingworld.crisis import store as S

DECISIONS = (
    ("detain elenwen", "detain_elenwen"), ("release elenwen", "release_elenwen"),
    ("detain envoy", "detain_envoy"), ("release envoy", "release_envoy"), ("commander captured", "commander_captured"),
    ("killed thalmor", "thalmor_killed"), ("thalmor killed", "thalmor_killed"), ("treated well", "prisoners_treated_well"),
    ("mistreated", "prisoners_mistreated"), ("repelled", "thalmor_repelled"), ("attacked", "whiterun_attacked"),
    ("negotiate", "negotiate"), ("concede", "concede"), ("refuse", "refuse"), ("threaten", "threaten"),
    ("agree", "agreement"),
)
NOT_PLAYER = {"thalmor_repelled": False, "whiterun_attacked": False}
COMMANDS = ("status", "seed", "tick", "odds", "moves", "capture", "rescue", "fail", "release", "home", "negotiate",
            "concede", "refuse", "threaten", "detain", "agree", "killed", "repelled", "mistreated", "treated",
            "commander", "attacked")


def parse(text: str | None) -> str | None:
    """'debug crisis <command> ...' as plain words, or None when the line is not a crisis test command."""
    words = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split()
    if "crisis" not in words:
        return None
    rest = words[words.index("crisis") + 1:]
    if rest and rest[0] not in COMMANDS:
        return None
    return " ".join(["debug", "crisis"] + rest)


def _after(words: list[str], key: str) -> str:
    i = words.index(key)
    rest = [w for w in words[i + 1:] if w not in ("companion", "at", "camp", "the")]
    return " ".join(rest)


def status(db, now: float) -> str:
    st = S.state(db)
    held = D.all_(db, held_only=True)
    plans = S.moves(db, status=("planned", "sent"))
    parts = [f"crisis {st.phase}, pressure {st.pressure:.2f} (since day {st.since_gt:.1f})",
             "Thalmor to you: " + P.describe(S.stance(db, "thalmor", "player")),
             "Thalmor to Whiterun: " + P.describe(S.stance(db, "thalmor", "whiterun"))]
    if held:
        parts.append("held: " + ", ".join(f"{S.name(db, d.npc_id)} by {d.captor} at {d.location_key or '?'} "
                                          f"({d.status}; ways back: {'/'.join(d.routes)})" for d in held))
    if plans:
        parts.append("Thalmor intend: " + ", ".join(f"{m['kind']} (day {m['due_gt']:.1f})" for m in plans[-4:]))
    return "; ".join(parts)


def odds(preset: str) -> str:
    from livingworld.tactics import assess as A, decide as T, doctrine as Doc
    d = Doc.preset(preset)
    cases = {
        "even": A.Observation("x", A.group("x", 4), A.group("y", 4)),
        "outnumbered": A.Observation("x", A.group("x", 3), A.group("y", 8, armor="heavy")),
        "strong": A.Observation("x", A.group("x", 8), A.group("y", 3)),
        "unseen at night": A.Observation("x", A.group("x", 4), A.group("y", 3, distance_m=30),
                                         A.Ground(night=True, unseen=True)),
        "unarmed civilians": A.Observation("x", A.group("x", 4), A.group("civilian", 2, armed=False, armor="clothes")),
    }
    return f"{preset}: " + ", ".join(f"{k} -> {T.decide(A.assess(o), d, 'patrol').action}" for k, o in cases.items())


def run(db, text: str | None, npc_id: int | None, now: float) -> str | None:
    words = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split()
    if "crisis" not in words:
        return None
    words = words[words.index("crisis") + 1:]
    joined = " ".join(words)
    if not words or words[0] == "status":
        director.catch_up(db, now)
        return status(db, now)
    if words[0] == "seed":
        seed = config.load_seed()
        m = re.search(r"day (\d+(?:\.\d+)?)", joined)
        if m:
            seed["at"] = float(m.group(1))
        return "crisis seed: " + "; ".join(SEED.apply(db, seed, now))
    if words[0] == "tick":
        return "crisis tick: " + ("; ".join(director.catch_up(db, now)) or "nothing new")
    if words[0] == "odds":
        try:
            return odds(words[1] if len(words) > 1 else "thalmor_justiciar")
        except KeyError as exc:
            return f"crisis odds: {exc}"
    if words[0] == "moves":
        return "crisis moves: " + ", ".join(f"{m['kind']} {m['status']} day {m['decided_gt']:.1f}" for m in S.moves(db)[-8:])
    if words[0] in ("capture", "rescue", "fail", "release", "home"):
        who = S.find_npc(db, _after(words, words[0]))
        if who is None:
            return f"crisis {words[0]}: nobody by that name"
        if words[0] == "capture":
            kind = "companion" if "companion" in words else "civilian"
            site = "thalmor_camp_whiterun" if "camp" in words else None
            did = D.capture(db, who, kind, "thalmor", now, location_key=site, taken_at="the Whiterun plains",
                            source="admin")
            return f"crisis capture: {S.name(db, who)} " + ("taken" if did else "not taken (child, already held, or companion capture off)")
        d = D.of_npc(db, who, held_only=words[0] != "home")
        if d is None:
            return f"crisis {words[0]}: {S.name(db, who)} is not held"
        if words[0] == "rescue":
            D.free(db, d.detainee_id, "rescued", now, source="admin")
        elif words[0] == "release":
            D.free(db, d.detainee_id, "released", now, by_player=True, source="admin")
        elif words[0] == "fail":
            return f"crisis: rescue of {S.name(db, who)} failed; moved to {D.rescue_failed(db, d.detainee_id, now, source='admin')}"
        else:
            D.home(db, d.detainee_id, now, source="admin")
        return f"crisis {words[0]}: {S.name(db, who)} done"
    for phrase, kind in DECISIONS:
        if phrase in joined:
            if kind in ("detain_elenwen", "detain_envoy"):
                _detain(db, kind, now)
            if kind in ("release_elenwen", "release_envoy"):
                _release(db, kind, now)
            director.record(db, kind, now, by_player=NOT_PLAYER.get(kind, True), source="admin")
            return f"crisis {kind}: " + status(db, now)
    return None


def _detain(db, kind: str, now: float) -> None:
    from livingworld.diplomacy import figures
    who = figures.npc_for(db, figures.figure("elenwen")) if kind == "detain_elenwen" else None
    if who is not None:
        D.capture(db, who, "envoy", "whiterun", now, location_key="dragonsreach_dungeon", taken_at="Dragonsreach",
                  source="admin")


def _release(db, kind: str, now: float) -> None:
    for d in D.all_(db, held_only=True, captor="whiterun"):
        D.free(db, d.detainee_id, "released", now, by_player=True, source="admin")
        if kind == "release_envoy":
            break
