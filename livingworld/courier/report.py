"""Read-only report of the courier network: python -m livingworld.courier.report --db <World>.sqlite [--decisions N]

Prints every letter to the player with its full history, then the latest autonomous decisions with their factors
(including the letters people chose not to write). Opens the database read-only; changes nothing.
"""
from __future__ import annotations

import argparse
import json
import sqlite3

from livingworld.courier import model as M


def lines(db, decisions: int = 30) -> list[str]:
    out = ["== Letters =="]
    for m in db.execute("SELECT * FROM v_courier_message ORDER BY created_gt, msg_id"):
        out.append(f"#{m['msg_id']} day {m['created_gt']:.2f} {M.name_of(db, m['sender_id'])} -> "
                   f"{M.name_of(db, m['recipient_id'])}: {m['category']}, {M.URGENCY_WORDS[m['urgency']]}, "
                   f"{m['reason_kind']} ({m['reason_key']}), now {m['state']}")
        out.append(f"    subject: {m['subject']}; place: {m['meeting_place'] or '-'}; ready {m['ready_gt']:.2f};"
                   f" expires {m['expires_gt']:.2f}")
        out.append(f"    sender's private reason: {m['private_note']}")
        for c in db.execute("SELECT * FROM v_courier_message_change WHERE msg_id = ? ORDER BY game_time, change_id",
                            (m["msg_id"],)):
            out.append(f"    {c['game_time']:.2f} {c['state']} {c['detail']}".rstrip())
    out.append("== Decisions (newest first) ==")
    for d in db.execute("SELECT * FROM v_courier_decision ORDER BY game_time DESC, decision_id DESC LIMIT ?",
                        (decisions,)):
        f = json.loads(d["factors_json"] or "{}")
        out.append(f"day {d['game_time']:.2f} {M.name_of(db, d['sender_id'])} {d['reason_kind']} {d['reason_key']}:"
                   f" {d['outcome']} as {d['category']} (score {d['score']:.2f}) {f.get('why', '')}".rstrip())
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True)
    ap.add_argument("--decisions", type=int, default=30)
    a = ap.parse_args(argv)
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    for line in lines(db, a.decisions):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
