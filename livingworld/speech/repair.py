"""Fix misheard Skyrim names and modern words already stored in NPC memories (speech/terms.py lists).

Before the sure-words list, "yarl", "Rifton", "Dragon's Reach", "Borgriff", "Calvary" ... reached NPCs as said,
and memories, diaries, knowledge and summaries kept them. This tool rewrites what is stored with the same lists
used live, so NPCs remember "the Jarl", "Riften", "Dragonsreach". Names are fixed everywhere (player lines too);
modern words ("mission", "teamwork", "intel") only in what NPCs remember in their own words (memories,
diaries, beliefs, summaries), never in the transcript of what was said.

World database::

    python -m livingworld.speech.repair db <world.sqlite>            # dry run: counts + examples, writes nothing
    python -m livingworld.speech.repair db <copy.sqlite> --apply     # writes (run on a copy first)

Summary files (Mantella's ``conversations/<world>``)::

    python -m livingworld.speech.repair summaries <conversations/world folder> --out <empty folder> [--db <world.sqlite>]

writes changed files under ``--out`` (originals only read). With ``--db`` the save-timeline notes of each changed
line (``summary_line``) are copied to the new line, so lines from an older save stay hidden after a reload.
``--words <words.txt>`` adds the player's own list. ``--names-only`` skips modern words.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import sqlite3
import sys
from pathlib import Path

from livingworld.speech import terms

# (table, text column, modern words too?)
TARGETS = [
    ("memory", "content", True),
    ("diary_entry", "text", True),
    ("belief", "statement", True),
    ("knowledge", "value", True),
    ("claim", "detail", True),
    ("utterance", "text", False),
]


def fix(words: terms.Words, text: str, period: bool) -> str:
    out = words.fix_names(text)
    return words.fix_period(out) if period else out


def repair_db(path: Path, words: terms.Words, apply: bool = False, names_only: bool = False):
    """(table, column, rowid, old, new) for every stored text that changes; written only with ``apply``."""
    db = sqlite3.connect(str(path))
    found = []
    try:
        have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        for table, col, period in TARGETS:
            if table not in have:
                continue
            for rowid, text in db.execute(f'SELECT rowid, "{col}" FROM "{table}"').fetchall():
                if not isinstance(text, str) or not text:
                    continue
                new = fix(words, text, period and not names_only)
                if new != text:
                    found.append((table, col, rowid, text, new))
        if apply and found:
            with db:
                for table, col, rowid, _old, new in found:
                    db.execute(f'UPDATE "{table}" SET "{col}" = ? WHERE rowid = ?', (new, rowid))
                fts = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"
                                                " AND upper(sql) LIKE '%VIRTUAL TABLE%'")]
                for name in fts:
                    db.execute(f'INSERT INTO "{name}"("{name}") VALUES (\'rebuild\')')
    finally:
        db.close()
    return found


def _hash(line: str) -> str:
    return hashlib.sha1(line.strip().encode("utf-8")).hexdigest()


def repair_summaries(folder: Path, out: Path, words: terms.Words, names_only: bool = False, db_path: Path | None = None):
    """(relative path, [(old line, new line)]) for every summary file that changes; new files go under ``out``."""
    changed = []
    db = sqlite3.connect(str(db_path)) if db_path else None
    try:
        for path in sorted(folder.rglob("*_summary_*.txt")):
            raw = path.read_text(encoding="utf-8")
            lines = raw.split("\n")
            new_lines = [fix(words, line, not names_only) for line in lines]
            if new_lines == lines:
                continue
            rel = path.relative_to(folder)
            dest = out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("\n".join(new_lines), encoding="utf-8", newline="")
            pairs = [(a, b) for a, b in zip(lines, new_lines) if a != b]
            changed.append((rel, pairs))
            if db is not None:
                key = f"{folder.name}/{rel.parent.as_posix()}"
                with db:
                    for old, new in pairs:
                        if not new.strip():
                            continue
                        db.execute("INSERT INTO summary_line (timeline_id, folder, line_hash, game_time)"
                                   " SELECT timeline_id, folder, ?, game_time FROM summary_line"
                                   " WHERE folder = ? AND line_hash = ?", (_hash(new), key, _hash(old)))
    finally:
        if db is not None:
            db.close()
    return changed


def _report(found) -> None:
    pairs = collections.Counter()
    for table, _col, _rowid, old, new in found:
        for a, b in _diff_words(old, new):
            pairs[(table, a, b)] += 1
    for (table, a, b), n in sorted(pairs.items(), key=lambda kv: -kv[1])[:80]:
        print(f"{n:5d}  {table:12s} {a!r} -> {b!r}")


def _diff_words(old: str, new: str):
    import difflib
    a, b = old.split(), new.split()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag != "equal":
            yield " ".join(a[i1:i2]), " ".join(b[j1:j2])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m livingworld.speech.repair", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    s = sub.add_parser("summaries")
    s.add_argument("folder", type=Path)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--db", type=Path)
    d = sub.add_parser("db")
    d.add_argument("path", type=Path)
    d.add_argument("--apply", action="store_true")
    d.add_argument("--examples", action="store_true", help="print every changed text")
    for p in (s, d):
        p.add_argument("--words", type=Path)
        p.add_argument("--names-only", action="store_true")
    a = ap.parse_args(argv)
    words = terms.Words(str(a.words) if a.words else None, create=False)
    if a.what == "summaries":
        if a.out.exists() and any(a.out.iterdir()):
            print(f"--out {a.out} is not empty; give an empty folder", file=sys.stderr)
            return 2
        changed = repair_summaries(a.folder, a.out, words, a.names_only, a.db)
        for rel, pairs in changed:
            print(f"== {rel}")
            for old, new in pairs:
                for x, y in _diff_words(old, new):
                    print(f"  {x!r} -> {y!r}")
        print(f"{len(changed)} summary file(s) changed; repaired copies in {a.out}")
        return 0
    found = repair_db(a.path, words, a.apply, a.names_only)
    if a.examples:
        for table, col, rowid, old, new in found:
            print(f"{table}.{col} rowid {rowid}:\n  - {old}\n  + {new}")
    _report(found)
    by_table = collections.Counter(t for t, *_ in found)
    print(f"{len(found)} stored text(s) {'repaired' if a.apply else 'would change (dry run)'}: "
          + ", ".join(f"{t} {n}" for t, n in by_table.most_common()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
