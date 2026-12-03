"""Undo place-claim wording that grounding wrongly put on people and ordinary words (before 2026-12-03).

Grounding (ME#125) rewrote names it took for invented places into "a place X called 'NAME' (nobody has found such a
place)". Its detector then took some people ("Jarl Laila Law-Giver", "Maul", "Indaryn") and ordinary words ("the
way", out of Ulfric's "the Way of the Voice") for places, so Mantella summary files and stored memories read
"Jarl a place Anuriel called 'Laila Law-Giver' (nobody has found such a place)". Reading code already undoes this
on the fly (``claims.unannotate``); this tool fixes what is stored, so the text is right everywhere.

Annotations of real invented places (the Beanery) are kept.

Summary files (Mantella's ``conversations/<world>/<NPC>/<NPC>_summary_*.txt``)::

    python -m livingworld.grounding.repair summaries <conversations/world folder> --out <empty folder>

writes every changed file, at the same relative path, under ``--out`` (the originals are not touched) and prints
each changed line. Copy the results over the originals after a backup.

World database::

    python -m livingworld.grounding.repair db <world.sqlite>            # dry run: lists what would change
    python -m livingworld.grounding.repair db <copy.sqlite> --apply     # writes (run on a copy first)

Scans every text column of every table. Without ``--apply`` nothing is written.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from livingworld.grounding import claims


def fix_text(text: str) -> str:
    return claims.unannotate(text)


def repair_summaries(folder: Path, out: Path) -> list[tuple[Path, list[tuple[str, str]]]]:
    """(relative path, [(old line, new line)]) for every summary file that changes; writes the new files under
    ``out``. The originals are only read."""
    changed = []
    for path in sorted(folder.rglob("*_summary_*.txt")):
        raw = path.read_text(encoding="utf-8")
        new = fix_text(raw)
        if new == raw:
            continue
        rel = path.relative_to(folder)
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(new, encoding="utf-8", newline="")
        pairs = [(a, b) for a, b in zip(raw.splitlines(), new.splitlines()) if a != b]
        changed.append((rel, pairs))
    return changed


def repair_db(path: Path, apply: bool = False) -> list[tuple[str, str, object, str, str]]:
    """(table, column, rowid, old, new) for every stored text that changes; written only with ``apply``."""
    db = sqlite3.connect(str(path))
    found = []
    try:
        rows = db.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"
                          " AND name NOT LIKE 'sqlite_%'").fetchall()
        # full-text indexes (memory_fts, content='memory') are not written directly: they and their shadow tables
        # are skipped and rebuilt from their content table after the repair
        fts = [n for n, sql in rows if "VIRTUAL TABLE" in (sql or "").upper()]
        tables = [n for n, _sql in rows if n not in fts and not any(n.startswith(f + "_") for f in fts)]
        for table in tables:
            cols = [r[1] for r in db.execute(f'PRAGMA table_info("{table}")').fetchall()
                    if (r[2] or "").upper() in {"TEXT", ""} or "CHAR" in (r[2] or "").upper()]
            for col in cols:
                try:
                    rows = db.execute(f'SELECT rowid, "{col}" FROM "{table}" WHERE "{col}" LIKE ?',
                                      ("%a place %",)).fetchall()
                except sqlite3.DatabaseError:
                    continue
                for rowid, text in rows:
                    if not isinstance(text, str):
                        continue
                    new = fix_text(text)
                    if new != text:
                        found.append((table, col, rowid, text, new))
        if apply and found:
            with db:
                for table, col, rowid, _old, new in found:
                    db.execute(f'UPDATE "{table}" SET "{col}" = ? WHERE rowid = ?', (new, rowid))
                for name in fts:
                    db.execute(f'INSERT INTO "{name}"("{name}") VALUES (\'rebuild\')')
    finally:
        db.close()
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m livingworld.grounding.repair", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    s = sub.add_parser("summaries")
    s.add_argument("folder", type=Path)
    s.add_argument("--out", type=Path, required=True)
    d = sub.add_parser("db")
    d.add_argument("path", type=Path)
    d.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    if a.what == "summaries":
        if a.out.exists() and any(a.out.iterdir()):
            print(f"--out {a.out} is not empty; give an empty folder", file=sys.stderr)
            return 2
        changed = repair_summaries(a.folder, a.out)
        for rel, pairs in changed:
            print(f"== {rel}")
            for old, new in pairs:
                print(f"  - {old}\n  + {new}")
        print(f"{len(changed)} summary file(s) changed; repaired copies in {a.out}")
        return 0
    found = repair_db(a.path, a.apply)
    for table, col, rowid, old, new in found:
        print(f"{table}.{col} rowid {rowid}:\n  - {old}\n  + {new}")
    print(f"{len(found)} stored text(s) {'repaired' if a.apply else 'would change (dry run)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
