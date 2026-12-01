"""The speech audit log: one JSON object per player line, raw and corrected side by side.

Written to ``<save folder>/data/livingworld/speech/<world>.jsonl`` (next to the world database, never
inside it, so a save reload or a migration never touches it). Each record holds the raw transcript, the
normalized text, every correction (heard, meant, confidence, reason, context), the STT quality and why,
the context used, the intent, the clarification verdict, wall-clock and game time.

Read it with ``python -m livingworld.speech.audit <file> [--last N] [--changed]``.
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
from typing import Any

MAX_BYTES = 5 * 1024 * 1024   # rolled over to <file>.1 past this
_lock = threading.Lock()


def path_for(db_path: str) -> str | None:
    if not db_path or db_path == ":memory:":
        return None
    folder = os.path.join(os.path.dirname(os.path.abspath(db_path)), "speech")
    world = os.path.splitext(os.path.basename(db_path))[0]
    return os.path.join(folder, f"{world}.jsonl")


def write(path: str | None, record: dict[str, Any]) -> bool:
    if not path:
        return False
    record = dict(record)
    record.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()))
    line = json.dumps(record, ensure_ascii=False, default=str)
    with _lock:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            if os.path.getsize(path) > MAX_BYTES:
                os.replace(path, path + ".1")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    return True


def read(path: str, last: int = 20, changed_only: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if changed_only and not (rec.get("normalized", {}).get("changed") or rec.get("verdict", {}).get("clarify")):
                continue
            out.append(rec)
    return out[-last:] if last else out


def describe(rec: dict[str, Any]) -> str:
    n = rec.get("normalized", {})
    lines = [f"[{rec.get('timestamp', '?')}] conv {rec.get('conv_id')}  confidence {n.get('confidence')} ({n.get('tier')})"
             f"  stt quality {n.get('stt_quality')}"]
    lines.append(f"  raw:        {n.get('raw')}")
    if n.get("changed"):
        lines.append(f"  normalized: {n.get('text')}")
    for c in n.get("corrections", []):
        mark = "applied" if c.get("applied") else "noted"
        lines.append(f"    {mark} {c.get('heard')!r} -> {c.get('meant')!r} {c.get('confidence')}: {c.get('reason')} [{c.get('context')}]")
    if n.get("stt_reasons"):
        lines.append(f"    stt: {'; '.join(n['stt_reasons'])}")
    it = rec.get("intent") or {}
    for p in it.get("parts", []):
        if p.get("kind") == "command":
            lines.append(f"  order: {', '.join(p.get('targets') or ['?'])} -> {p.get('action') or p.get('action_words') or '?'}"
                         f"{' at ' + p['location'] if p.get('location') else ''}"
                         f"{' (' + p['objective'] + ')' if p.get('objective') else ''}")
    v = rec.get("verdict") or {}
    if v.get("clarify"):
        lines.append(f"  CLARIFY: {'; '.join(v.get('reasons', []))}")
    if rec.get("held_actions"):
        lines.append(f"  held actions: {', '.join(rec['held_actions'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Show the Living World speech audit log")
    ap.add_argument("file")
    ap.add_argument("--last", type=int, default=20)
    ap.add_argument("--changed", action="store_true", help="only lines that were corrected or asked about")
    args = ap.parse_args(argv)
    for rec in read(args.file, args.last, args.changed):
        print(describe(rec))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
