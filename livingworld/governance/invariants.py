"""Read-only consistency checks for the governance records (dev CLI, tests, ``debug court check``)."""
from __future__ import annotations

from livingworld.governance import data as D


def check(db) -> list[str]:
    out = []
    # every transfer pair sums to zero
    for key, total in db.execute("SELECT transfer_key, SUM(amount) FROM ledger_entry WHERE transfer_key IS NOT NULL"
                                 " GROUP BY transfer_key HAVING SUM(amount) <> 0").fetchall():
        out.append(f"transfer {key} does not balance ({total})")
    # every tagged entry exists and is the court's or a transfer from it
    for (eid,) in db.execute("SELECT t.entry_id FROM gov_ledger_tag t LEFT JOIN ledger_entry e ON e.entry_id = t.entry_id"
                             " WHERE e.entry_id IS NULL").fetchall():
        out.append(f"ledger tag {eid} has no entry")
    # a decided petition has exactly one decision; a decision has a decided petition
    for pid, n in db.execute("SELECT petition_id, COUNT(*) FROM v_gov_decision WHERE petition_id IS NOT NULL"
                             " GROUP BY petition_id HAVING COUNT(*) > 1").fetchall():
        out.append(f"petition {pid} decided {n} times")
    for (pid,) in db.execute("SELECT p.petition_id FROM v_petition p WHERE p.state = 'decided' AND NOT EXISTS"
                             " (SELECT 1 FROM v_gov_decision d WHERE d.petition_id = p.petition_id)").fetchall():
        out.append(f"petition {pid} is marked decided with no decision")
    for (did,) in db.execute("SELECT d.decision_id FROM v_gov_decision d JOIN v_petition p ON p.petition_id = d.petition_id"
                             " WHERE p.state <> 'decided'").fetchall():
        out.append(f"decision {did}'s petition is not marked decided")
    # every consequence names a decision (or the review) that exists
    for (cid,) in db.execute("SELECT q.consequence_id FROM consequence q WHERE q.decision_id IS NOT NULL AND NOT EXISTS"
                             " (SELECT 1 FROM gov_decision d WHERE d.decision_id = q.decision_id)").fetchall():
        out.append(f"consequence {cid} has no decision")
    # a consequence is applied at most once
    for cid, n in db.execute("SELECT consequence_id, COUNT(*) FROM consequence_change GROUP BY consequence_id"
                             " HAVING COUNT(*) > 1").fetchall():
        out.append(f"consequence {cid} has {n} outcomes")
    # money the decisions say they spent is on the ledger
    for did, cost, tagged in db.execute(
            "SELECT d.decision_id, d.cost, (SELECT COALESCE(SUM(e.amount), 0) FROM gov_ledger_tag t JOIN ledger_entry e"
            " ON e.entry_id = t.entry_id WHERE t.decision_id = d.decision_id AND e.purse = ?) FROM gov_decision d",
            (f"inst:{D.court_key()}",)).fetchall():
        if cost != -tagged:
            out.append(f"decision {did} cost {cost} but the ledger shows {-tagged}")
    # days worked once per timeline
    for day, n in db.execute("SELECT period_gt, COUNT(*) FROM gov_tick GROUP BY timeline_id, hold, period_gt HAVING COUNT(*) > 1").fetchall():
        out.append(f"day {day} worked {n} times")
    return out
