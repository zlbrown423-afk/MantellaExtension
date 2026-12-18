"""Builds perception records exactly as the Living World build of MantellaListenerScript.psc writes them.

Used by tests and for simulating game events without Skyrim::

    rec = grab(actors.player("Torvar"), actors.gerdur(), node="NPC L Forearm [LLar]", seconds=4.2,
               game_days=3.51, location="Riverwood", witnesses=[seen(actors.hod(), 4.0, rank_to_target=4)])
    session.start([...], context_extra={KEY_EVENTS: [rec]})
"""
from __future__ import annotations

from typing import Any

from src.http.communication_constants import communication_constants as comm_consts

from livingworld.perception.records import KEY_ATTIRE, KEY_EVENTS  # noqa: F401  (re-exported for tests)
from livingworld.store.identity import KEY_BASE_PLUGIN, KEY_REF_PLUGIN

_counter = 0


def _key(prefix: str = "sim") -> str:
    global _counter
    _counter += 1
    return f"{prefix}-{_counter}"


def actor_field(actor_json: dict[str, Any]) -> str:
    return "^".join([
        str(actor_json[comm_consts.KEY_ACTOR_REFID]), str(actor_json[comm_consts.KEY_ACTOR_BASEID]),
        actor_json.get(KEY_REF_PLUGIN, ""), actor_json.get(KEY_BASE_PLUGIN, ""),
        "1" if actor_json.get(comm_consts.KEY_ACTOR_ISPLAYER) else "0", str(actor_json[comm_consts.KEY_ACTOR_NAME])])


def seen(actor_json: dict[str, Any], distance_m: float, los: bool = True, rank_to_actor: int | None = 0,
         rank_to_target: int | None = 0, angle: float | None = None, asleep: bool = False) -> str:
    rank = lambda r: "" if r is None else str(r)  # noqa: E731
    sight = f"{1 if los else 0}"
    if angle is not None or asleep:   # newer builds: facing angle and sleep (perception/senses.py)
        sight += f";{'' if angle is None else angle};{1 if asleep else 0}"
    return f"{distance_m:.1f}^{sight}^{rank(rank_to_actor)}^{rank(rank_to_target)}^{actor_field(actor_json)}"


def grab(actor_json: dict[str, Any], target_json: dict[str, Any], node: str | None, seconds: float,
         game_days: float, location: str = "Riverwood", hand: str = "L", witnesses: list[str] | None = None,
         target_rank: int | None = 0, key: str | None = None, area: str | None = None,
         consent: str | None = None, allowed: str | None = None) -> str:
    parts = [f"v=1", f"key={key or _key()}", "type=grab", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(actor_json)}", f"target={actor_field(target_json)}", f"node={node or ''}",
             f"area={area or ''}",
             f"hand={hand}", f"dur={seconds}", f"trank={'' if target_rank is None else target_rank}"]
    if consent:   # touch consent (livingworld/touch), as the game adds it
        parts.append(f"consent={consent}")
    if allowed:
        parts.append(f"allowed={allowed}")
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def consume(actor_json: dict[str, Any], item: str, game_days: float, is_food: bool = True, via: str = "higgs_mouth",
            location: str = "Riverwood", quantity: int = 1, witnesses: list[str] | None = None,
            key: str | None = None) -> str:
    parts = ["v=1", f"key={key or _key()}", "type=consume", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(actor_json)}", f"item={item}", "item_form=0", f"food={1 if is_food else 0}",
             f"via={via}", f"qty={quantity}"]
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def attire(actor_json: dict[str, Any], cover: str, game_days: float, body: str = "", location: str = "Riverwood",
           witnesses: list[str] | None = None, key: str | None = None, via: str | None = None,
           sex: str | None = None, erect: bool = False, eyes_covered: bool = False,
           player_size: float | None = None) -> str:
    """What ``actor_json`` wears in the body slot: cover is 'clothing', 'armor' or 'none'.
    The game lists witnesses only when cover is 'none'. ``via='action'``: the NPC chose it (Undress / Dress).
    The player's record also says when he is visibly aroused (``erect``) or has his eyes covered."""
    parts = ["v=1", f"key={key or _key('attire')}", "type=attire", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(actor_json)}", f"body={body}", f"cover={cover}"]
    if via:
        parts.append(f"via={via}")
    if sex:
        parts.append(f"sex={sex}")
    if player_size is not None:
        parts.append(f"psize={player_size}")
    if erect:
        parts.append("erect=1")
    if eyes_covered:
        parts.append("eyes=1")
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def fight(actor_json: dict[str, Any], hp: float, game_days: float, location: str = "Riverwood",
          key: str | None = None) -> str:
    """Someone who fought beside the player, sent when the player's fight ends (``hp``: lowest health share)."""
    return "|".join(["v=1", f"key={key or _key('fight')}", "type=fight", f"gt={game_days}", f"loc={location}",
                     f"actor={actor_field(actor_json)}", f"hp={hp}"])


def swim(actor_json: dict[str, Any], seconds: float, game_days: float, location: str = "Riverwood",
         key: str | None = None) -> str:
    """The player stopped swimming after ``seconds``."""
    return "|".join(["v=1", f"key={key or _key('swim')}", "type=swim", f"gt={game_days}", f"loc={location}",
                     f"actor={actor_field(actor_json)}", f"dur={seconds}"])


def purchase(buyer_json: dict[str, Any], seller_json: dict[str, Any], item: str, quantity: int, gold: int,
             game_days: float, payer: str = "player", party_json: dict[str, Any] | None = None,
             location: str = "Sleeping Giant Inn", witnesses: list[str] | None = None, key: str | None = None) -> str:
    """A round bought by the OrderDrinks action, as MantellaRepository.LwRecordPurchase writes it."""
    parts = ["v=1", f"key={key or _key()}", "type=purchase", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(buyer_json)}", f"target={actor_field(seller_json)}", f"item={item}", "item_form=0",
             f"qty={quantity}", f"gold={gold}", f"payer={payer}"]
    if party_json:
        parts.append(f"party={actor_field(party_json)}")
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


# ---- reputation (S2): MantellaRepository.LwFlushGift / LwRecordTheft / LwRecordHit ----

def gift(giver_json: dict[str, Any], receiver_json: dict[str, Any], item: str, game_days: float, quantity: int = 1,
         gold: int = 0, via: str = "gift_menu", location: str = "Riverwood", witnesses: list[str] | None = None,
         key: str | None = None) -> str:
    parts = ["v=1", f"key={key or _key('gift')}", "type=gift", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(giver_json)}", f"target={actor_field(receiver_json)}", f"item={item}",
             f"qty={quantity}", f"gold={gold}", f"via={via}", "trank=0"]
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def theft(thief_json: dict[str, Any], item: str, game_days: float, owner: str = "", victim_json: dict[str, Any] | None = None,
          quantity: int = 1, gold: int = 0, via: str = "take", location: str = "Riverwood",
          witnesses: list[str] | None = None, key: str | None = None) -> str:
    parts = ["v=1", f"key={key or _key('theft')}", "type=theft", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(thief_json)}"]
    if victim_json:
        parts.append(f"target={actor_field(victim_json)}")
    parts += [f"item={item}", f"qty={quantity}", f"gold={gold}", f"via={via}", f"owner={owner}"]
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def hit(attacker_json: dict[str, Any], victim_json: dict[str, Any], game_days: float, weapon: str = "",
        via: str = "assault", location: str = "Riverwood", witnesses: list[str] | None = None,
        key: str | None = None, **contact: Any) -> str:
    """``contact``: intent indicators a newer game build adds (hp0, hp1, drawn, src, team, vc, pre, streak, ...)."""
    parts = ["v=1", f"key={key or _key('hit')}", "type=hit", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(attacker_json)}", f"target={actor_field(victim_json)}", f"item={weapon}",
             f"via={via}", "trank=0"]
    parts += [f"{k}={int(v) if isinstance(v, bool) else v}" for k, v in contact.items()]
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def watch(player_json: dict[str, Any], task: int, win: int, game_days: float, target_json: dict[str, Any] | None = None,
          location: str = "Whiterun", key: str | None = None) -> str:
    """A watch window on the player's guard shift came due (G2e): someone came over (``target_json``), or not."""
    parts = ["v=1", f"key={key or _key('watch')}", "type=watch", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(player_json)}"]
    if target_json is not None:
        parts.append(f"target={actor_field(target_json)}")
    parts += [f"via={'approach' if target_json is not None else 'observe'}", f"win={win}", f"task={task}"]
    return "|".join(parts)


def jail(player_json: dict[str, Any], prisoner_json: dict[str, Any], arrest: int, via: str, game_days: float,
         location: str = "Dragonsreach Dungeon", key: str | None = None) -> str:
    """G2f: the game locked up (``jailed``) or let out (``released``) someone the player arrested."""
    return "|".join(["v=1", f"key={key or _key('jail')}", "type=jail", f"gt={game_days}", f"loc={location}",
                     f"actor={actor_field(player_json)}", f"target={actor_field(prisoner_json)}", f"via={via}",
                     f"task={arrest}"])


def presence(target_json: dict[str, Any], what: str, game_days: float, player_json: dict[str, Any] | None = None,
             distance_m: float | None = None, seconds: float | None = None, count: int = 1,
             location: str = "Riverwood", key: str | None = None, about: str | None = None,
             extra: dict[str, Any] | None = None) -> str:
    """A body language record (``livingworld/bodylang/presence.py``): what the player did near ``target``."""
    from livingworld.harness import actors
    parts = ["v=1", f"key={key or _key('presence')}", "type=presence", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(player_json or actors.player('Torvar'))}", f"target={actor_field(target_json)}",
             f"what={what}"]
    if distance_m is not None:
        parts.append(f"dist={distance_m}")
    if seconds is not None:
        parts.append(f"dur={seconds}")
    parts.append(f"n={count}")
    if about is not None:
        parts.append(f"about={about}")
    for name, value in (extra or {}).items():
        parts.append(f"{name}={value}")
    return "|".join(parts)


def react(actor_json: dict[str, Any], player_json: dict[str, Any], game_days: float, via: str = "victim",
          victim_json: dict[str, Any] | None = None, area: str = "left shoulder", seconds: float = 6.0,
          location: str = "Whiterun", key: str | None = None) -> str:
    """Someone reacting on the spot to the player's hands on them: the person grabbed, or a guard who saw it."""
    parts = ["v=1", f"key={key or _key('react')}", "type=react", f"gt={game_days}", f"loc={location}",
             f"actor={actor_field(actor_json)}", f"target={actor_field(player_json)}", f"via={via}",
             f"area={area}", f"dur={seconds}"]
    if victim_json is not None:
        parts.append(f"party={actor_field(victim_json)}")
    return "|".join(parts)


def scene(people: list[dict[str, Any]], game_days: float, acts: list[str] | tuple[str, ...] = (), via: str = "end",
          seconds: float = 300.0, touches: int = 0, slaps: int = 0, forced: bool = False, climax: int = 0,
          thread: int = 0, scene_id: str = "OStimStandingKissMF", location: str = "Whiterun",
          witnesses: list[str] | None = None, key: str | None = None, player_size: float | None = None) -> str:
    """An OStim scene (``intimacy/``): the player first when they are in it. ``via=now`` is the live snapshot."""
    parts = ["v=1", f"key={key or _key('scene')}", "type=scene", f"gt={game_days}", f"loc={location}", f"via={via}",
             f"thread={thread}", f"scene={scene_id}", f"actor={actor_field(people[0])}",
             f"target={actor_field(people[1])}"]
    if len(people) > 2:
        parts.append(f"party={actor_field(people[2])}")
    parts += [f"acts={','.join(acts)}", f"touch={touches}", f"slap={slaps}", f"forced={1 if forced else 0}",
              f"climax={climax}", f"dur={seconds}"]
    if player_size is not None:
        parts.append(f"psize={player_size}")
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def climax(actor_json: dict[str, Any], partner_json: dict[str, Any], game_days: float, acts: tuple[str, ...] = (),
           sex: str = "m", location: str = "Whiterun", witnesses: list[str] | None = None, thread: int = 0,
           key: str | None = None) -> str:
    """Someone in a followed OStim scene climaxed (``intimacy/climax.py``); ``acts`` the scene's acts right then."""
    parts = ["v=1", f"key={key or _key('climax')}", "type=climax", f"gt={game_days}", f"loc={location}",
             f"thread={thread}", "scene=OStimTest", f"actor={actor_field(actor_json)}",
             f"target={actor_field(partner_json)}", f"acts={','.join(acts)}", f"sex={sex}"]
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def arousal(player_json: dict[str, Any], game_days: float, erect: bool = True, cover: str = "none", level: int = 2,
            player_size: float | None = None, location: str = "Riverwood", witnesses: list[str] | None = None,
            key: str | None = None) -> str:
    """The player's erection crossing "visibly aroused" (``intimacy/arousal.py``)."""
    parts = ["v=1", f"key={key or _key('arousal')}", "type=arousal", f"gt={game_days}", f"loc={location}",
             f"via={'erect' if erect else 'soft'}", f"actor={actor_field(player_json)}", f"cover={cover}",
             f"level={level}"]
    if player_size is not None:
        parts.append(f"psize={player_size}")
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)


def eyes(player_json: dict[str, Any], game_days: float, covered: bool = True, location: str = "Riverwood",
         witnesses: list[str] | None = None, key: str | None = None) -> str:
    """The player covering (or uncovering) their eyes with the LWCoverEyes power."""
    parts = ["v=1", f"key={key or _key('eyes')}", "type=eyes", f"gt={game_days}", f"loc={location}",
             f"via={'covered' if covered else 'uncovered'}", f"actor={actor_field(player_json)}"]
    parts += [f"w={w}" for w in witnesses or []]
    return "|".join(parts)
