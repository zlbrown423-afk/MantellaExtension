"""The few real places an NPC needs in the prompt: the named buildings of the town they are in, and the other towns
of the hold. A short list (about 15 names, ~60 tokens), chosen by where the conversation is; never the whole map.

Why: the Beanery was invented because Dirge, asked where people talk, had no tavern names for Riften in his prompt
and the model filled the gap. With the Bee and Barb and the Ragged Flagon in front of it, the model names those.
The rule line also gives an honest way out ("the tavern by the market") and leaves deliberate lies to the
character.
"""
from __future__ import annotations

from livingworld.grounding.gazetteer import Gazetteer, gazetteer

_LABEL = {"inn": "inn", "tavern": "tavern", "shop": "shop", "smithy": "smithy", "guild": "guild",
          "temple": "temple", "castle": "the jarl's seat", "jail": "jail", "landmark": "", "district": "district"}


def lines(location: str, who: str, g: Gazetteer | None = None) -> list[str]:
    g = g or gazetteer()
    settlement = g.settlement_for(location or "")
    out: list[str] = []
    if settlement:
        venues = g.venues(settlement)
        if venues:
            named = ", ".join(f"{p.name} ({_LABEL.get(p.kind, '')})" if _LABEL.get(p.kind) else p.name for p in venues)
            out.append(f"Real places in {settlement}: {named}.")
        others = g.other_settlements(settlement)
        if others:
            out.append(f"Other towns nearby: {', '.join(others)}.")
    out.append(f"When {who} sends someone somewhere, name a real place: one of these, one from {who}'s own memories, "
               f"or a well-known place of Skyrim. If {who} does not know a name, say so or describe it plainly "
               f"('the tavern by the market'). Never make up a new inn, shop or landmark by accident; a deliberate "
               f"lie that suits the character is still allowed.")
    return out
