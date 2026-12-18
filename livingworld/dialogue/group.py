"""Group talk with one NPC per AI call.

Upstream Mantella writes every NPC's lines in one AI call from one prompt that holds every NPC's
bio and memories, and switches speaker whenever the reply says "Hod:" (audit risks R1 to R3).
Here each speaker gets their own call:

* the prompt is the one-on-one prompt built for that NPC alone, so it holds only their identity
  and their own recalled rows, plus a note saying who else is present;
* the shared conversation is shown from their side: their own past lines as the assistant,
  everyone else's as "Name: text", and the player's lines without notes private to another NPC
  (dialogue/private_notes.py);
* the reply can only be that NPC's. A line that tries to switch to another speaker is cut off
  there and logged, because the only characters the reply parser knows are the speaker and the player.

Who speaks: the NPC the player spoke to by name ("Lydia, ..."; a name only mentioned does not count, see
attribution.py), otherwise the NPC who has gone longest without speaking
(never the one who spoke last, so a crowd takes turns instead of the first-listed NPC answering every
time). In a crowd of ``CROWD_NPCS`` or more NPCs each reply is asked to stay to a sentence or two. If the
speaker names another NPC in their reply, that NPC answers next, up to ``MAX_SPEAKERS`` per turn.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from src import utils
from src.characters_manager import Characters
from src.conversation.conversation_type import pc_to_npc
from src.llm.message_thread import message_thread
from src.llm.messages import AssistantMessage, Message, UserMessage
from src.llm.sentence import Sentence
from src.llm.sentence_content import SentenceContent, SentenceTypeEnum

from livingworld.dialogue import attribution, party, private_notes

logger = utils.get_logger()

MAX_SPEAKERS = 2
CROWD_NPCS = 3   # three NPCs and the player: a ceremony, a briefing, a table

CROWD_NOTE = """
This is a crowded conversation: keep your reply to one or two short sentences, and leave room for the others to speak."""

GROUP_NOTE = """

# Others present
{others} {are} also here with you and {player}. You speak only as {name}. Never write lines for {others_or} or for {player}.
Lines spoken by others are shown as "Name: what they said". Reply with {name}'s next words only, with no name in front."""


class PlainMessage(Message):
    """A message passed to the AI as written (Mantella's own classes reformat their text)."""

    def __init__(self, role: str, text: str) -> None:
        super().__init__(text)
        self.role = role

    def get_formatted_content(self) -> str:
        return self.text

    def get_openai_message(self):
        return {"role": self.role, "content": self.text}

    def get_dict_formatted_string(self) -> str:
        return str(self.get_openai_message())


def mentions(text: str, name: str) -> int:
    """Position of the first mention of ``name`` (or its first word) in ``text``, or -1."""
    best = -1
    for candidate in {name, name.split(" ")[0]}:
        if len(candidate) < 3:
            continue
        m = re.search(rf"\b{re.escape(candidate)}\b", text, re.IGNORECASE)
        if m and (best < 0 or m.start() < best):
            best = m.start()
    return best


def last_user_text(messages: message_thread) -> str:
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], UserMessage):
            return messages[i].text
    return ""


def last_npc_speaker(messages: message_thread) -> str | None:
    """The speaker id (``attribution.speaker_key``) of the NPC who spoke last, from the record."""
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], AssistantMessage):
            for content in reversed(messages[i].sentences):
                if content.text.strip() and not content.speaker.is_player_character:
                    return attribution.speaker_key(content.speaker)
    return None


def choose_first_speaker(messages: message_thread, npcs: list[Any]) -> Any:
    """Who answers the player: the NPC the player spoke to by name ("Lydia, ..."), otherwise the NPC who has
    gone longest without speaking. A name only mentioned ("Lydia told me...") does not make that NPC the one
    spoken to; people only talked about go after the others when nobody was addressed."""
    text = last_user_text(messages)
    addressed = attribution.addressed_in(text, npcs)
    if addressed:
        return addressed[0]
    talked_about = {attribution.speaker_key(c) for c in attribution.referenced_in(text, npcs)}
    last = last_npc_speaker(messages)
    spoke = speaking_order(messages)
    rested = [c for c in npcs if attribution.speaker_key(c) != last]
    if rested:
        not_about = [c for c in rested if attribution.speaker_key(c) not in talked_about] or rested
        return min(not_about, key=lambda c: spoke.get(attribution.speaker_key(c), -1))   # ties keep the listed order
    return npcs[0]


def speaking_order(messages: message_thread) -> dict[str, int]:
    """Where in the conversation each NPC last spoke (higher = more recently), by speaker id. NPCs who never
    spoke are absent."""
    spoke: dict[str, int] = {}
    position = 0
    for i in range(len(messages)):
        if isinstance(messages[i], AssistantMessage):
            for content in messages[i].sentences:
                if content.text.strip() and not content.speaker.is_player_character:
                    position += 1
                    spoke[attribution.speaker_key(content.speaker)] = position
    return spoke


def speaker_view(characters: Characters, speaker: Any) -> Characters:
    view = Characters()
    player = characters.get_player_character()
    if player:
        view.add_or_update_character(player)
    view.add_or_update_character(speaker)
    return view


def heard_spans(characters: Any, name: str, total: int) -> list[tuple[int, int]] | None:
    """The message ranges ``name`` was present for, from the conversation's join / leave log (the same rule
    Mantella's summaries use). The exchange just before a join (the player's line that called them over and
    the reply to it) counts as heard, see ``thread_for``. None when the log has nothing on them (heard everything, as before)."""
    try:
        log = characters.get_participation_log()
    except AttributeError:
        return None
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for event, who, index in log:
        if who != name:
            continue
        if event == "join" and start is None:
            start = index
        elif event == "leave" and start is not None:
            spans.append((start, index))
            start = None
    if start is not None:
        spans.append((start, total))
    return spans or None


def thread_for(speaker: Any, system_prompt: str, messages: message_thread, config: Any,
               this_turn: list[tuple[str, str]], spans: list[tuple[int, int]] | None = None) -> message_thread:
    """The shared conversation as ``speaker`` sees it: only the messages they were there for (``spans``,
    from ``heard_spans``; None = all of it)."""
    thread = message_thread(config, system_prompt)
    heard: set[int] | None = None
    if spans is not None:
        heard = set()
        for start, end in spans:
            first = max(1, min(start, len(messages)))
            back = first - 1   # the exchange that called them over: back to the player's last line before the join
            while back >= 1 and not isinstance(messages[back], UserMessage):
                back -= 1
            if back >= 1 and first - back <= 3:
                first = back
            heard.update(range(first, min(end, len(messages))))
    pending: list[tuple[str, str]] = []

    def push(role: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if pending and pending[-1][0] == role:
            pending[-1] = (role, pending[-1][1] + "\n" + text)
        else:
            pending.append((role, text))

    for i in range(1, len(messages)):
        if heard is not None and i not in heard:
            continue   # said before this speaker joined, or after they left: they never heard it
        message = messages[i]
        if isinstance(message, UserMessage):
            # the player's words always carry the player's name, so a line merged under another NPC's
            # labelled line can never read as that NPC still talking (attribution.py)
            push("user", attribution.labelled_user_message(message, speaker).get_formatted_content())
        elif isinstance(message, AssistantMessage):
            for role, text in attribution.own_and_foreign(message, speaker):   # own lines by speaker id, not name
                push(role, text)
        # tool calls, tool results and images are left out of the per-speaker view
    for name, text in this_turn:
        push("user", f"{name}: {text}")
    if not pending or pending[-1][0] != "user":
        push("user", "(continue)")
    for role, text in pending:
        thread.add_message(PlainMessage(role, text))
    return thread


class TurnQueue:
    """Passes sentences to the game's queue but holds back the end-of-turn marker until every
    speaker in the turn has finished."""

    def __init__(self, inner: Any, mute: set[str] | None = None, hold: bool = False) -> None:
        self.inner = inner
        self.spoken: list[Sentence] = []
        self.mute = mute or set()   # speakers asked for a remark only if they have one: their "..." is dropped
        self.hold = hold            # social scenes: lines wait until the turn is done, so a parting line can carry
        self.held: list[Sentence] = []   # the remove-character action (livingworld/social/scenes)

    @property
    def is_more_to_come(self) -> bool:
        return self.inner.is_more_to_come

    @is_more_to_come.setter
    def is_more_to_come(self, value: bool) -> None:
        if value:
            self.inner.is_more_to_come = True

    def put(self, sentence: Sentence) -> None:
        if not sentence.text.strip() and not sentence.actions and sentence.is_system_generated_sentence:
            return  # one speaker's end marker, not the end of the turn
        if (sentence.speaker.name in self.mute and not sentence.actions and not sentence.is_system_generated_sentence
                and party.is_silent(sentence.text)):
            return  # a companion who had nothing to add
        self.spoken.append(sentence)
        if self.hold:
            self.held.append(sentence)
            return
        self.inner.put(sentence)

    def release(self, actions: list[dict] | None = None) -> None:
        """Scene turns: pass the held lines on, with ``actions`` on the last spoken one."""
        held, self.held = self.held, []
        if actions:
            last = next((s for s in reversed(held) if s.text.strip()), None)
            if last is not None:
                last.actions.extend(a for a in actions if a not in last.actions)
        for sentence in held:
            self.inner.put(sentence)

    def finish(self, speaker: Any) -> None:
        self.release()
        self.inner.is_more_to_come = False
        self.inner.put(Sentence(SentenceContent(speaker, "", SentenceTypeEnum.SPEECH, True), "", 0))


class GroupTurn:
    def __init__(self, living_world: Any) -> None:
        self.living_world = living_world

    def run(self, chat_manager: Any, messages: message_thread, characters: Characters, queue: Any,
            actions: list, tools: list | None, game: Any) -> None:
        context = self.living_world.context
        config = context.config
        npcs = characters.get_non_player_characters()
        player = characters.get_player_character()
        plan = None
        scene_turn = getattr(self.living_world, "scene_turn", None)
        if scene_turn is not None and player is None:
            plan = scene_turn(npcs)   # social scene: the coordinator already chose the speaker (social/scenes)
        party_turn = getattr(self.living_world, "party_turn", None)
        if plan is None and party_turn is not None:
            plan = party_turn(npcs, player, last_user_text(messages))   # a companion speaking for the player
        scene = bool(getattr(plan, "scene", False))
        first = plan.order[0] if plan is not None else choose_first_speaker(messages, npcs)
        if plan is not None:
            order = list(plan.order)
        else:   # everyone the player spoke to by name answers ("Gerdur, Hod, ..."), in that order
            addressed = attribution.addressed_in(last_user_text(messages), npcs)
            order = addressed[:MAX_SPEAKERS] if addressed else [first]
        notes = plan.notes if plan is not None else {}
        this_turn: list[tuple[str, str]] = []
        turn_queue = TurnQueue(queue, plan.mute if plan is not None else None, hold=scene)
        stop_event = chat_manager._ChatManager__stop_generation
        chat_manager.living_world_holds_generation = True
        try:
            while order:
                speaker = order.pop(0)
                if stop_event.is_set():
                    break
                others = [c.name for c in npcs if c.name != speaker.name]
                focused = context.focused_on(speaker)
                if scene:   # the speaker's own identity and memories, written for talk without the player
                    prompt = plan.system_prompt(focused, config)
                else:
                    prompt = pc_to_npc(config).generate_prompt(focused)
                if others and not scene:
                    prompt += GROUP_NOTE.format(
                        others=", ".join(others), are="is" if len(others) == 1 else "are",
                        others_or=" or ".join(others), name=speaker.name,
                        player=player.name if player else "the player")
                if len(npcs) >= CROWD_NPCS and not scene:
                    prompt += CROWD_NOTE
                prompt += notes.get(speaker.name, "")
                # a companion walking with the player heard it all, even when Mantella added them late
                companion = getattr(self.living_world, "hears_whole_conversation", lambda c: False)(speaker)
                thread = thread_for(speaker, prompt, messages, config, this_turn,
                                    None if companion else heard_spans(characters, speaker.name, len(messages)))
                before = len(turn_queue.spoken)
                started = time.perf_counter()
                status, error = "ok", None
                usage: list = []
                try:
                    with self.living_world.usage_for(speaker) as usage:   # AI cost logging
                        asyncio.run(chat_manager.process_response(speaker, turn_queue, thread,
                                                                  speaker_view(characters, speaker),
                                                                  actions, tools, game))
                except Exception as e:  # process_response handles its own API errors; this is a safety net
                    status, error = "error", str(e)
                    logger.exception(f"Living World: turn for {speaker.name} failed")
                latency = int((time.perf_counter() - started) * 1000)
                said = " ".join(s.text.strip() for s in turn_queue.spoken[before:]
                                if s.speaker.name == speaker.name and s.text.strip())
                self._clear_false_discard(chat_manager, npcs)
                self.living_world.record_dialogue_call(chat_manager, speaker, latency, status, error, usage)
                if scene:   # one speaker per scene turn; the coordinator picks the next one
                    actions_after: list = []
                    try:
                        actions_after = plan.done(speaker, said) or []
                    except Exception:
                        logger.exception(f"Living World: scene bookkeeping after {speaker.name}'s line failed")
                    turn_queue.release(actions_after)
                    if said:
                        this_turn.append((speaker.name, said))
                    break
                if said:
                    this_turn.append((speaker.name, said))
                    spoken = {n for n, _ in this_turn}
                    # only someone the speaker spoke to by name answers next, not someone merely mentioned
                    order.extend(c for c in attribution.addressed_in(said, [c for c in npcs if c is not speaker])
                                 if c.name not in spoken and c not in order)
                if len(this_turn) >= MAX_SPEAKERS:
                    break
        finally:
            chat_manager.living_world_holds_generation = False
            turn_queue.finish(first)
            chat_manager._ChatManager__is_generating = False

    @staticmethod
    def _clear_false_discard(chat_manager: Any, npcs: list[Any]) -> None:
        """A reply that tried to speak as another NPC who IS present was cut off on purpose; that must
        not be reported back to the AI as "unrecognized character"."""
        discarded = chat_manager.discarded_character_name
        if discarded and any(mentions(discarded, c.name) >= 0 for c in npcs):
            logger.log(23, f"Living World: cut off a reply that tried to speak as {discarded}")
            chat_manager.clear_discarded_character_name()
