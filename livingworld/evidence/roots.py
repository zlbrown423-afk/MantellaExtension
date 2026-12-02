"""Where an exhibit really comes from.

Two exhibits are independent only when their roots differ. A witness is their own root. Something heard is traced
up the chain of custody that ``knowledge`` already keeps (``parent_know_id``, ``told_by_id``) to the first person
who held it; ten people repeating one rumour share that root, so repetition never counts as corroboration. A
document, a ledger entry or an official record is its own root, so everyone quoting one letter is one source.
"""
from __future__ import annotations

from dataclasses import dataclass

from livingworld.evidence import standards as ST


@dataclass(frozen=True)
class Root:
    key: str
    known: bool          # the chain reaches someone who saw it (or a document); False = we only know the last teller
    is_witness: bool     # the root is a person who saw it or took part


def _person(db, npc_id: int | None) -> str:
    if npc_id is None:
        return "unknown"
    row = db.execute("SELECT is_player FROM npc WHERE npc_id = ?", (npc_id,)).fetchone()
    return "player" if row and row[0] else f"npc:{npc_id}"


def trace(db, know_id: int) -> tuple[int | None, str | None, int | None]:
    """Walk a knowledge row up its chain of custody. Returns (first holder, their origin, the teller they name when
    the chain stops at a told copy with no parent)."""
    limit = int(ST.standards().get("root_walk_max", 20))
    seen: set[int] = set()
    current = know_id
    holder = origin = teller = None
    for _ in range(limit):
        row = db.execute("SELECT holder_id, origin, told_by_id, parent_know_id FROM knowledge WHERE know_id = ?",
                         (current,)).fetchone()
        if row is None:
            break
        holder, origin, teller, parent = row
        seen.add(current)
        if parent is None or parent in seen:
            break
        current = parent
    return holder, origin, teller


def root_of(db, *, provenance: str, source_id: int | None = None, told_by_id: int | None = None,
            know_id: int | None = None, document_key: str | None = None, ledger_entry_id: int | None = None,
            diary_entry_id: int | None = None) -> Root:
    if provenance in ("witnessed", "participated"):
        return Root(_person(db, source_id), True, True)
    if provenance == "document":
        if ledger_entry_id is not None:
            key = db.execute("SELECT COALESCE(transfer_key, CAST(entry_id AS TEXT)) FROM ledger_entry WHERE entry_id = ?",
                             (ledger_entry_id,)).fetchone()
            return Root(f"ledger:{key[0] if key else ledger_entry_id}", True, False)
        if diary_entry_id is not None:
            return Root(f"diary:{diary_entry_id}", True, False)
        return Root(f"doc:{_norm(document_key)}", True, False)
    if provenance == "record":
        return Root(f"record:{_norm(document_key)}", True, False)
    if provenance == "object":
        return Root(f"object:{_norm(document_key)}", True, False)
    if provenance == "reported":
        if know_id is not None:
            holder, origin, teller = trace(db, know_id)
            if origin in ("witnessed", "self") and holder is not None:
                return Root(_person(db, holder), True, True)
            if teller is not None:
                return Root(_person(db, teller), False, False)
            if holder is not None:
                return Root(_person(db, holder), False, False)
        if told_by_id is not None:
            return Root(_person(db, told_by_id), False, False)
        return Root(f"unknown:{_person(db, source_id)}", False, False)
    # inferred or unknown: the person's own conviction is their own root, and counts as an allegation only
    return Root(_person(db, source_id) if source_id is not None else f"unknown:{_norm(document_key)}", False, False)


def _norm(text: str | None) -> str:
    return " ".join((text or "unnamed").lower().split())[:80]
