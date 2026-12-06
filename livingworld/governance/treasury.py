"""The court's purse on the civic ledger: opening balance, weekly taxes and costs, decisions' money, tags."""
from __future__ import annotations

from livingworld.civic import institutions, ledger
from livingworld.governance import core
from livingworld.governance import data as D


def purse() -> str:
    return ledger.purse_of(D.court_key())


def balance(db, at_gt: float | None = None) -> int:
    return ledger.balance(db, purse(), at_gt)


def tag(db, entry_id: int, category: str, line: str, decision_id: int | None = None) -> None:
    if entry_id:
        db.execute("INSERT INTO gov_ledger_tag (entry_id, timeline_id, category, budget_line, decision_id) VALUES (?,?,?,?,?)",
                   (entry_id, core.timeline(db), category, line, decision_id))


def ensure_open(db, gt: float) -> bool:
    """The court and its opening balance, once per save (True when opened now)."""
    jarl = core.official_id(db, "jarl")
    institutions.ensure(db, D.court_key(), "the Jarl's court of Whiterun", "court", gt, D.hold(), jarl)
    seen = db.execute("SELECT 1 FROM gov_ledger_tag t JOIN v_ledger_entry e ON e.entry_id = t.entry_id"
                      " WHERE e.purse = ? AND t.category = 'opening' LIMIT 1", (purse(),)).fetchone()
    if seen:
        return False
    amount = int(D.treasury().get("opening", 0))
    entry = ledger.record(db, purse(), amount, "opening", gt, None, "the court's treasury as the clerk's books begin")
    tag(db, entry, "opening", "opening")
    return True


def week_lines(db, gt: float, week: int) -> tuple[int, int]:
    """Taxes in, wages and upkeep out, for one week. Returns (in, out)."""
    got = spent = 0
    for l in D.income():
        tag(db, ledger.record(db, purse(), l.amount, l.kind, gt, l.words, f"week {week}: {l.words}"), l.category, l.line)
        got += l.amount
    for l in D.expense():
        tag(db, ledger.record(db, purse(), -l.amount, l.kind, gt, l.words, f"week {week}: {l.words}"), l.category, l.line)
        spent += l.amount
    return got, spent


def spend(db, cost: int, gt: float, memo: str, category: str, line: str, decision_id: int | None,
          to_purse: str | None = None) -> None:
    """A decision's money: positive cost leaves the court (to another purse when named), negative comes in."""
    if cost == 0:
        return
    if to_purse and cost > 0:
        key = ledger.transfer(db, purse(), to_purse, cost, "gift", gt, memo)
        for (entry_id,) in db.execute("SELECT entry_id FROM ledger_entry WHERE transfer_key = ? AND purse = ?",
                                      (key, purse())).fetchall():
            tag(db, entry_id, category, line, decision_id)
        return
    kind = "gift" if cost > 0 else "fee"
    tag(db, ledger.record(db, purse(), -cost, kind, gt, None, memo), category, line, decision_id)


def week_totals(db, since_gt: float, until_gt: float) -> tuple[int, int]:
    got = spent = 0
    for e in ledger.entries(db, purse(), since_gt, until_gt):
        if e.kind == "opening":
            continue
        if e.amount > 0:
            got += e.amount
        else:
            spent -= e.amount
    return got, spent


def reserve_weeks(db, at_gt: float | None = None) -> float:
    out = max(1, D.weekly_expense())
    return round(balance(db, at_gt) / out, 2)
