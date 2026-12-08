"""The courier service: which letters a courier can carry now, dispatch, receipt, retries, expiry and the journal.

The game (LWCourier.esp) asks on each location change ("poll"). Letters whose travel time has passed are offered;
the plugin puts one Sealed Letter in the vanilla courier's satchel and says which letters ride with it
("dispatched"). The vanilla courier finds the player at a later location change, outside dungeons, and hands it
over ("received"): every dispatched letter is then delivered. Reading the letter ("read") shows each one; the answer
menu sends "answer". A letter stuck with the courier is sent again by the plugin after a few days ("dispatched" with
retry); after three failed tries it is lost. Letters nobody could carry before their deadline expire.

Save reloads: every state is a timeline-scoped row, so an older save sees the letters as they were in it, which is
also what its courier satchel holds.
"""
from __future__ import annotations

import json

from livingworld.courier import compose as C
from livingworld.courier import model as M
from livingworld.courier import outcomes as OC
from src import utils

logger = utils.get_logger()

MAX_PER_POLL = 3
MAX_TRIES = 3
REREAD = 3


def ready(db, player: int, now: float) -> list:
    return [m for m in M.messages(db, M.WAITING, player) if m["ready_gt"] <= now < m["expires_gt"]][:MAX_PER_POLL]


def summons(db, player: int) -> list[dict]:
    """Open summons (the player said they will come), for the journal objectives: name, reference, place."""
    out = []
    for m in M.messages(db, M.SUMMONS_OPEN, player):
        row = db.execute("SELECT display_name, plugin, ref_form_id FROM npc WHERE npc_id = ?", (m["sender_id"],)).fetchone()
        form = 0
        try:
            form = int(str(row["ref_form_id"] or "0"), 16) & 0xFFFFFF if row else 0
        except ValueError:
            form = 0
        out.append({"msg_id": m["msg_id"], "name": row["display_name"] if row else "someone", "form": form,
                    "plugin": (row["plugin"] if row else "") or "Skyrim.esm", "place": m["meeting_place"] or ""})
    return out


def unread(db, player: int) -> int:
    return len(M.messages(db, ("delivered",), player))


def dispatched(db, ids: list[int], now: float, retry: bool = False) -> int:
    """The plugin gave these letters to the courier. With ``retry`` the letter in the satchel was stuck: every letter
    still in flight counts a failed try (lost after three), and is sent again."""
    n = 0
    if retry:
        for m in M.messages(db, M.IN_FLIGHT):
            tries = sum(1 for s in M.states_of(db, m["msg_id"]) if s == "failed") + 1
            if tries >= MAX_TRIES:
                M.change(db, m["msg_id"], "lost", now, f"{tries} tries")
                logger.log(23, f"Living World courier [deliver] letter {m['msg_id']} lost after {tries} tries")
            else:
                M.change(db, m["msg_id"], "failed", now, f"try {tries}")
                M.change(db, m["msg_id"], "dispatched", now, f"retry {tries}")
                logger.log(23, f"Living World courier [deliver] letter {m['msg_id']} sent again (try {tries + 1})")
                n += 1
    for msg_id in ids:
        m = M.message(db, int(msg_id))
        if m is None or m["state"] not in M.WAITING:
            continue
        M.change(db, m["msg_id"], "dispatched", now)
        logger.log(23, f"Living World courier [deliver] letter {m['msg_id']} from {M.name_of(db, m['sender_id'])}"
                       f" handed to the courier ({M.URGENCY_WORDS[m['urgency']]})")
        n += 1
    return n


def _report_delivered(db, msg, now: float) -> None:
    if msg["link_kind"] != "report" or not M.table_exists(db, "v_report_delivery"):
        return
    if db.execute("SELECT 1 FROM v_report_delivery WHERE report_id = ?", (msg["link_id"],)).fetchone():
        return
    r = db.execute("SELECT * FROM v_report WHERE report_id = ?", (msg["link_id"],)).fetchone()
    if r is None:
        return
    db.execute("INSERT OR IGNORE INTO report_delivery (report_id, timeline_id, delivered_gt) VALUES (?,?,?)",
               (r["report_id"], M.timeline(db), now))
    try:
        from livingworld.intel.routing import hand_over
        for intel_id in json.loads(r["items_json"] or "[]"):
            route = db.execute("SELECT * FROM v_intel_route WHERE intel_id = ? AND to_id = ? AND from_id = ?",
                               (intel_id, r["recipient_id"], r["author_id"])).fetchone()
            if route is not None and not db.execute("SELECT 1 FROM v_intel_delivery WHERE route_id = ?",
                                                    (route["route_id"],)).fetchone():
                hand_over(db, route, now)
    except Exception:
        logger.exception("Living World courier: could not hand over the report's items; carrying on")


def received(db, now: float) -> tuple[list, str, str]:
    """The courier handed the Sealed Letter over: every letter in flight is delivered.
    Returns (letters, notification line, popup text for critical news)."""
    got = []
    for m in M.messages(db, M.IN_FLIGHT):
        M.change(db, m["msg_id"], "delivered", now)
        if m["link_kind"] == "dip_invitation":
            OC._invitation(db, M.message(db, m["msg_id"]), "delivered", now)
        _report_delivered(db, m, now)
        got.append(M.message(db, m["msg_id"]))
        logger.log(23, f"Living World courier [deliver] letter {m['msg_id']} from {M.name_of(db, m['sender_id'])}"
                       f" delivered on day {now:.2f} ({now - m['created_gt']:.2f} d after it was written)")
    if not got:
        return [], "", ""
    names = []
    for m in got:
        n = M.name_of(db, m["sender_id"])
        if n not in names:
            names.append(n)
    top = max(m["urgency"] for m in got)
    what = {1: "a letter", 2: "a letter", 3: "an urgent letter", 4: "an urgent dispatch"}[top] if len(got) == 1 \
        else f"{len(got)} letters"
    notice = f"A courier brings {what} from {', '.join(names[:3])}. (Read the Sealed Letter.)"
    popup = "\n\n".join(C.shown(db, m) for m in got if m["urgency"] >= 4)
    return got, notice, popup


def read(db, player: int, now: float) -> list[tuple[int, str, int]]:
    """The letters to show when the Sealed Letter is read: (msg_id, text, needs an answer). Unread and unanswered
    first; with none, the last few for reading again."""
    rows = [m for m in M.messages(db, ("delivered", "read"), player)
            if m["state"] == "delivered" or m["response_required"]]
    out = []
    for m in rows:
        needs = int(bool(m["response_required"]))
        if m["state"] == "delivered":
            M.change(db, m["msg_id"], "read", now)
            logger.log(23, f"Living World courier [player] letter {m['msg_id']} read")
        out.append((m["msg_id"], C.shown(db, m), needs))
    if out:
        return out
    old = db.execute("SELECT * FROM v_courier_message WHERE recipient_id = ? AND state NOT IN"
                     " ('queued','dispatched','failed','expired','lost','withdrawn') ORDER BY created_gt DESC LIMIT ?",
                     (player, REREAD)).fetchall()
    return [(m["msg_id"], C.shown(db, m), 0) for m in old]


def sweep(db, gt: float) -> int:
    """Deadlines: undelivered letters expire, unanswered ones are ignored, promised visits never made are missed."""
    n = 0
    for m in M.messages(db, M.WAITING):
        if m["expires_gt"] <= gt:
            M.change(db, m["msg_id"], "expired", gt, "no courier reached the player in time")
            logger.log(23, f"Living World courier [deliver] letter {m['msg_id']} expired undelivered")
            n += 1
    for m in M.messages(db, M.IN_FLIGHT):
        if m["expires_gt"] + 3.0 <= gt:
            M.change(db, m["msg_id"], "lost", gt, "never handed over")
            logger.log(23, f"Living World courier [deliver] letter {m['msg_id']} lost (never handed over)")
            n += 1
    for m in M.messages(db, ("delivered", "read")):
        if m["response_required"] and m["expires_gt"] <= gt:
            OC.ignored(db, m, gt)
            n += 1
    for m in M.messages(db, M.SUMMONS_OPEN):
        if OC.deadline(m) <= gt:
            OC.missed(db, m, gt)
            n += 1
    return n
