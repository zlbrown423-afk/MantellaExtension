"""What the playthrough itself remembers of the embassy incident. Read-only.

    python -m livingworld.crisis.recover --world <data/livingworld/World.sqlite>
        [--conversations <data/Skyrim/conversations/World>]

Looks for the incident in the Living World database (conversations held at the embassy, lines and memories that
mention the embassy, a ceasefire, Elenwen or the Dragonsreach meeting) and, if given, in Mantella's own summary
files (``[Day N, time]`` headers). Prints what it found with game days, whether Ulfric, Galmar, Elenwen, Tullius
and Balgruuf have been met (and so can be given their memory now), and a suggested ``--at`` day for
``livingworld.crisis.seed``. Opens the database read-only (immutable), so it is safe while Mantella runs.
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import sqlite3
import sys

WORDS = ("embassy", "elenwen", "ceasefire", "cease-fire", "cease fire", "thalmor", "dragonsreach", "tullius")
STRONG = ("embassy", "ceasefire", "cease-fire", "cease fire")
FIGURES = {"ulfric": "0001414D", "galmar": "00014128", "elenwen": "00013269", "tullius": "0001327E",
           "balgruuf": "00013BBD"}
DAY = re.compile(r"\[Day\s+(\d+(?:\.\d+)?)", re.I)


def _norm(base: str) -> str:
    s = (base or "").upper()
    return s[2:].rjust(8, "0") if s.startswith("0X") else s.rjust(8, "0")


def _hits(text: str) -> list[str]:
    t = (text or "").lower()
    return [w for w in WORDS if w in t]


def scan_db(path: str) -> dict:
    db = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    out: dict = {"met": {}, "conversations": [], "lines": [], "memories": []}
    for key, base in FIGURES.items():
        r = [row for row in db.execute("SELECT npc_id, display_name, base_form_id FROM npc WHERE plugin = 'Skyrim.esm'")
             if _norm(row["base_form_id"]) == base]
        out["met"][key] = r[0]["display_name"] if r else None
    for r in db.execute("SELECT conv_id, location, started_gt FROM conversation WHERE lower(location) LIKE '%embassy%'"
                        " ORDER BY started_gt"):
        names = [x[0] for x in db.execute("SELECT n.display_name FROM participant p JOIN npc n ON n.npc_id = p.npc_id"
                                          " WHERE p.conv_id = ?", (r["conv_id"],))]
        out["conversations"].append((r["started_gt"], r["location"], names))
    for r in db.execute("SELECT u.game_time, n.display_name, u.text FROM utterance u JOIN npc n ON n.npc_id = u.speaker_id"
                        " ORDER BY u.game_time"):
        h = _hits(r["text"])
        if any(w in h for w in STRONG) or len(h) >= 2:
            out["lines"].append((r["game_time"], r["display_name"], r["text"][:220]))
    for r in db.execute("SELECT m.occurred_gt, n.display_name, m.content FROM memory m JOIN npc n ON n.npc_id = m.owner_id"
                        " WHERE m.superseded_by IS NULL ORDER BY m.occurred_gt"):
        h = _hits(r["content"])
        if any(w in h for w in STRONG):
            out["memories"].append((r["occurred_gt"], r["display_name"], r["content"][:220]))
    db.close()
    return out


def scan_summaries(folder: str) -> list[tuple[float | None, str, str]]:
    found = []
    for path in sorted(glob.glob(os.path.join(folder, "*", "*_summary_*.txt"))):
        who = os.path.basename(os.path.dirname(path)).split(" - ")[0]
        day = None
        with open(path, encoding="utf-8", errors="replace") as fh:
            for para in fh.read().split("\n"):
                m = DAY.search(para)
                if m:
                    day = float(m.group(1))
                if any(w in para.lower() for w in STRONG):
                    found.append((day, who, para.strip()[:260]))
    return found


def suggest_day(db_found: dict, summaries: list) -> float | None:
    days = [c[0] for c in db_found["conversations"]] + [l[0] for l in db_found["lines"]
                                                       if "embassy" in l[2].lower()]
    if days:
        return round(min(days), 2)
    sd = [d for d, _, t in summaries if d is not None and "embassy" in t.lower()]
    return min(sd) - 1 if sd else None     # summary days count from 1 (assumption, see intel notes)


def report(world: str, conversations: str | None) -> str:
    f = scan_db(world)
    summaries = scan_summaries(conversations) if conversations and os.path.isdir(conversations) else []
    lines = [f"Embassy incident: what {os.path.basename(world)} remembers", ""]
    lines.append("Met so far: " + ", ".join(f"{k} {'yes' if v else 'no'}" for k, v in f["met"].items()))
    lines.append("")
    lines.append(f"Conversations held at the embassy: {len(f['conversations'])}")
    lines += [f"  day {gt:.2f} {loc}: {', '.join(n)}" for gt, loc, n in f["conversations"][:20]]
    lines.append(f"Lines that mention it: {len(f['lines'])}")
    lines += [f"  day {gt:.2f} {who}: {txt}" for gt, who, txt in f["lines"][:40]]
    lines.append(f"Memories that mention it: {len(f['memories'])}")
    lines += [f"  day {gt:.2f} {who}: {txt}" for gt, who, txt in f["memories"][:20]]
    if conversations:
        lines.append(f"Mantella summaries that mention it: {len(summaries)}")
        lines += [f"  day {d if d is not None else '?'} {who}: {t}" for d, who, t in summaries[:30]]
    day = suggest_day(f, summaries)
    lines.append("")
    lines.append(f"Suggested --at for the seed: {day if day is not None else 'none found (use the day you remember)'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--world", required=True)
    ap.add_argument("--conversations", default=None)
    args = ap.parse_args(argv)
    if not os.path.exists(args.world):
        print(f"no such database: {args.world}", file=sys.stderr)
        return 2
    print(report(args.world, args.conversations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
