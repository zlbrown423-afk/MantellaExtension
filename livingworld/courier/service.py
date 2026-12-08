"""The game's courier requests (LWCourier.esp, outside conversations) and the conversation-start work.

``handle`` answers one request on an open transaction; ``integration.py`` finds the world and never lets an error
reach the game. Every reply carries the open summons and the unread count, so the plugin keeps the journal in step.
"""
from __future__ import annotations

from typing import Any

from livingworld import courier as K
from livingworld.courier import decide as DC
from livingworld.courier import delivery as D
from livingworld.courier import model as M
from livingworld.courier import outcomes as OC
from src import utils

logger = utils.get_logger()

OPS = ("poll", "dispatched", "received", "read", "answer")


def _ints(value: Any) -> list[int]:
    out = []
    for v in value or []:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            pass
    return out


def _state_keys(db, player: int) -> dict[str, Any]:
    s = D.summons(db, player)
    return {K.KEY_SUMMONS_NAMES: [x["name"] for x in s], K.KEY_SUMMONS_FORMS: [x["form"] for x in s],
            K.KEY_SUMMONS_PLUGINS: [x["plugin"] for x in s], K.KEY_SUMMONS_PLACES: [x["place"] for x in s],
            K.KEY_UNREAD: D.unread(db, player)}


def empty_reply() -> dict[str, Any]:
    return {K.KEY_OP: "", K.KEY_IDS: [], K.KEY_READY_SENDERS: [], K.KEY_READY_URGENCY: [], K.KEY_TEXTS: [],
            K.KEY_NEEDS: [], K.KEY_NOTICE: "", K.KEY_POPUP: "", K.KEY_SUMMONS_NAMES: [], K.KEY_SUMMONS_FORMS: [],
            K.KEY_SUMMONS_PLUGINS: [], K.KEY_SUMMONS_PLACES: [], K.KEY_UNREAD: 0}


def handle(db, request: dict[str, Any], now: float) -> dict[str, Any]:
    reply = empty_reply()
    op = str(request.get(K.KEY_OP) or "poll").lower()
    reply[K.KEY_OP] = op
    player = M.player_id(db)
    if player is None or op not in OPS:
        return reply
    if op == "poll":
        DC.catch_up(db, now)
        D.sweep(db, now)
        letters = D.ready(db, player, now)
        reply[K.KEY_IDS] = [m["msg_id"] for m in letters]
        reply[K.KEY_READY_SENDERS] = [M.name_of(db, m["sender_id"]) for m in letters]
        reply[K.KEY_READY_URGENCY] = [m["urgency"] for m in letters]
        if letters:
            logger.log(23, f"Living World courier [deliver] poll at {request.get(K.KEY_LOCATION) or '?'}: "
                           f"{len(letters)} letter(s) ready")
    elif op == "dispatched":
        D.dispatched(db, _ints(request.get(K.KEY_IDS)), now, bool(request.get(K.KEY_RETRY)))
    elif op == "received":
        _got, reply[K.KEY_NOTICE], reply[K.KEY_POPUP] = D.received(db, now)
    elif op == "read":
        shown = D.read(db, player, now)
        reply[K.KEY_IDS] = [s[0] for s in shown]
        reply[K.KEY_TEXTS] = [s[1] for s in shown]
        reply[K.KEY_NEEDS] = [s[2] for s in shown]
    elif op == "answer":
        try:
            msg_id = int(request.get(K.KEY_ID) or 0)
        except (TypeError, ValueError):
            msg_id = 0
        reply[K.KEY_NOTICE] = OC.answer(db, msg_id, str(request.get(K.KEY_RESPONSE) or "").lower(),
                                        str(request.get(K.KEY_STANCE) or "").lower() or None, now)
    reply.update(_state_keys(db, player))
    return reply


def conversation_start(db, npc_ids: list[int], now: float) -> dict[int, list[str]]:
    """Catch up, settle meetings with anyone present whose summons is open, and the prompt lines for each sender."""
    DC.catch_up(db, now)
    player = M.player_id(db)
    out: dict[int, list[str]] = {}
    if player is None:
        return out
    for npc in npc_ids:
        if npc == player or not M.may_write(db, npc):
            continue
        met = OC.meet(db, npc, player, now)
        lines = OC.prompt_lines(db, npc, player, now, met)
        if lines:
            out[npc] = lines
    return out
