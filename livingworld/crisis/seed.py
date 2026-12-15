"""Setting the crisis's starting point: the embassy incident, which the game never recorded.

    python -m livingworld.crisis.seed --world <data/livingworld/World.sqlite> [--file embassy_seed.json] [--at DAY]
        [--apply]

Without ``--apply`` it works on a temporary COPY of the world and prints what it would write (nothing on disk
changes). With ``--apply`` it first makes a verified backup next to the database (``*.before-crisis-seed``), then
writes. Close Mantella first. In game the same thing is the test command "debug crisis seed" (or "debug crisis
seed day 61").

What it writes, all on the save timeline (a save from before ``at`` does not see it):
* one ``crisis.embassy`` world event, with the player and everyone in ``present`` Living World has met as
  participants; each of them gets their own first-person memory and a small change of view of the player;
* one public claim ("<player> stormed the Thalmor Embassy ...") held by those people only, which spreads from
  there through the normal gossip channels;
* the player's intention (the Dragonsreach meeting) as a private fact held only by ``intent_known_by``;
* the ``embassy_ceasefire`` effect: the Thalmor's grievance and grudging respect, and the crisis in its
  diplomatic phase.
People in ``present`` not met yet are listed on the event and get the same when first met (``attach_pending``).
Running it twice changes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile

from livingworld.crisis import config
from livingworld.crisis import director
from livingworld.crisis import store as S

TOPIC = "crisis:embassy"


def _figure_npc(db, key: str) -> int | None:
    from livingworld.diplomacy import figures
    fig = figures.figure(key)
    return figures.npc_for(db, fig) if fig else None


def embassy_event(db):
    rows = S.events(db, "embassy")
    return rows[-1] if rows else None


def apply(db, seed: dict, now: float) -> list[str]:
    """Write the embassy incident. Returns report lines. Idempotent."""
    if embassy_event(db) is not None:
        return ["the embassy incident is already recorded on this timeline; nothing written"]
    at = float(seed["at"]) if seed.get("at") is not None else now
    pid = S.player_id(db)
    if pid is None:
        return ["no player in this world yet; start a conversation in game first"]
    present = {p["key"]: p for p in seed.get("present", [])}
    met = {k: _figure_npc(db, k) for k in present}
    known = [n for n in met.values() if n is not None]
    pending = [k for k, n in met.items() if n is None]
    payload = {"present": sorted(present), "pending": pending, "claim": seed.get("claim", ""),
               "intent": seed.get("intent", ""), "intent_known_by": seed.get("intent_known_by", [])}
    location = seed.get("location", "Thalmor Embassy")
    ev = S.event(db, "embassy", payload, at, location=location, actors=[pid] + known, source="admin")
    report = [f"crisis.embassy event {ev} at day {at:.2f} in {location}"]
    for key, npc_id in met.items():
        if npc_id is not None:
            report.append(_give(db, ev, key, npc_id, present[key], payload, at))
    for key in pending:
        report.append(f"{key}: not met yet; gets the memory when first met")
    if seed.get("claim"):
        S.claim(db, pid, seed["claim"], at, ev, location=location, valence=0.2, magnitude=0.85)
        report.append(f"claim held by the {len(known)} person(s) who were there; it spreads by gossip from them")
    director.apply_effect(db, "embassy_ceasefire", at, ev, source="seed")
    st = S.state(db)
    report.append(f"crisis: {st.phase}, pressure {st.pressure:.2f}; Thalmor towards you: "
                  + ", ".join(f"{k} {v:+.2f}" for k, v in S.stance(db, "thalmor", "player").items()))
    return report


def _give(db, ev: int, key: str, npc_id: int, person: dict, payload: dict, at: float) -> str:
    pid = S.player_id(db)
    mem = S.remember(db, npc_id, person.get("memory") or "I was at the Thalmor Embassy when it was stormed.", at, ev,
                     about=[pid], location="Thalmor Embassy", importance=0.95, valence=0.0, intensity=0.9,
                     created_by="admin")
    if person.get("toward_player"):
        S.feel(db, npc_id, pid, person["toward_player"], "the embassy ceasefire", at, ev, mem)
    if key in payload.get("intent_known_by", []) and payload.get("intent"):
        S.knows(db, npc_id, TOPIC, "dragonborn_intent", payload["intent"], at, event_id=ev, privacy="private")
    return f"{key}: memory {'written' if mem else 'already there'}"


def attach_pending(db, npc_id: int, now: float) -> bool:
    """Someone listed as present at the embassy is met for the first time: give them what they would have had.
    Seed text comes from the event itself and the seed file. Returns True when something was written."""
    ev = embassy_event(db)
    if ev is None:
        return False
    payload = json.loads(ev["payload_json"])
    pending = payload.get("pending") or []
    if not pending:
        return False
    from livingworld.diplomacy import figures
    fig = figures.figure_of(db, npc_id)
    if fig is None or fig.key not in pending:
        return False
    if db.execute("SELECT 1 FROM event_witness WHERE event_id = ? AND npc_id = ?", (ev["event_id"], npc_id)).fetchone():
        return False
    db.execute("INSERT OR IGNORE INTO event_witness (event_id, npc_id, how) VALUES (?,?, 'participated')",
               (ev["event_id"], npc_id))
    person = next((p for p in config.load_seed().get("present", []) if p.get("key") == fig.key), {})
    _give(db, ev["event_id"], fig.key, npc_id, person, payload, ev["game_time"])
    from livingworld.social import claims
    claims.witnesses_added(db, ev["event_id"], [npc_id])
    return True


# ---- command line ----

def _backup(path: str) -> str:
    dest = path + ".before-crisis-seed"
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    out = sqlite3.connect(dest)
    with out:
        src.backup(out)
    ok = out.execute("PRAGMA integrity_check").fetchone()[0]
    src.close()
    out.close()
    if ok != "ok":
        raise SystemExit(f"backup {dest} failed its integrity check ({ok}); nothing written")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--world", required=True, help="the world database (data/livingworld/<World>.sqlite)")
    ap.add_argument("--file", default=None, help="seed file (default: the one shipped in crisis/data)")
    ap.add_argument("--at", type=float, default=None, help="game day the embassy happened (overrides the file)")
    ap.add_argument("--apply", action="store_true", help="write to the world (after a verified backup)")
    args = ap.parse_args(argv)
    if not os.path.exists(args.world):
        print(f"no such database: {args.world}", file=sys.stderr)
        return 2
    seed = config.load_seed(args.file)
    if args.at is not None:
        seed["at"] = args.at
    from livingworld.store.world_store import WorldStore
    if args.apply:
        print(f"backup: {_backup(args.world)}")
        target = args.world
    else:
        tmp = tempfile.mkdtemp(prefix="crisis-seed-")
        target = os.path.join(tmp, os.path.basename(args.world))
        shutil.copy2(args.world, target)
        for ext in ("-wal", "-shm"):
            if os.path.exists(args.world + ext):
                shutil.copy2(args.world + ext, target + ext)
        print(f"dry run on a copy: {target}")
    store = WorldStore(target)
    store.migrate()
    with store.transaction() as db:
        now = db.execute("SELECT COALESCE(MAX(game_time), 0) FROM utterance").fetchone()[0]
        for line in apply(db, seed, float(now)):
            print("  " + line)
    store.close()
    print("written" if args.apply else "dry run only: run again with --apply to write")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
