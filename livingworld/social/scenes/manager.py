"""The life of a social scene inside one Mantella conversation.

1. The player says a step-back line with two or more NPCs present (``step_back_note``). Everyone hears a shared
   note; when the NPCs have answered, the player-talk reply carries ``KEY_STEP_BACK`` and the game takes the player
   out of the conversation.
2. The game's next request lists only the NPCs (``participants_changed``): the scene starts, with those NPCs as
   members, on the active save timeline.
3. Each time the game asks for more (``next_turn``), the scene is checked (same timeline, switch on, caps, two
   members left) and the coordinator scores who wants to speak. Nobody: a silent tick; two in a row end it.
4. The chosen speaker's turn runs through group talk with their own prompt (``turn_plan``); their reply may open
   with a scene tag (``tags.py``). Afterwards (``turn_done``) engagement, subject and lines are updated, and a
   speaker who chose to leave says their line with Mantella's remove-character action attached.
5. The player casting on a member brings them back into the conversation: the scene is suspended and nothing
   autonomous runs until they step back again. A save load or the conversation ending ends the scene.

Player priority holds by construction: Mantella runs one conversation at a time, the scene IS that conversation,
and no scene turn runs while the player is in it.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from livingworld import mood as moods
from livingworld.social import traits as social_traits
from livingworld.social.scenes import (KEY_STEP_BACK, cooldown_hours, debug, enabled, max_duration_seconds, max_lines,
                                       max_participants, prompt, scoring, store, tags, words)
from src import utils

logger = utils.get_logger()

SILENT_TICKS_TO_END = 2
LEAVE_ACTION = "mantella_remove_character"   # src/http/communication_constants.ACTION_REMOVECHARACTER


@dataclass
class TurnPlan:
    """What group talk needs for one scene turn: one speaker, their scene note, their system prompt."""
    order: list
    notes: dict[str, str]
    system_prompt: Callable[[Any, Any], str]
    done: Callable[[Any, str], list]
    mute: set = field(default_factory=set)
    scene: bool = True


class SceneDesk:
    """One per Living World session; holds at most one open scene (v0.1)."""

    pause_seconds = 2.5   # between two silent ticks (tests set 0)

    def __init__(self, living_world: Any) -> None:
        self.lw = living_world
        self.scene_id: int | None = None
        self.player_name: str | None = None
        self._step_back_pending = False     # the player said it; waiting for the NPCs' answers to finish
        self._step_back_sent = False        # the game was asked to take the player out
        self._speaker: Any = None           # this turn's chosen speaker
        self._tag: dict[str, tags.Tag] = {}  # speaker name -> tag seen this turn
        self._leaving: dict[str, str] = {}  # speaker name -> reason, after their parting line
        self._recent: list[str] = []
        self._addressed: set[int] = set()

    # ---- helpers ----
    @property
    def store_(self):
        return self.lw.store

    def _npc_id(self, character: Any, gt: float) -> int:
        return self.lw._npc_ids.get(character.ref_id) or self.lw._register(character, gt)

    def _scene(self, db) -> store.Scene | None:
        return store.get(db, self.scene_id) if self.scene_id is not None else None

    def is_active(self, context: Any | None = None) -> bool:
        if self.scene_id is None or not enabled():
            return False
        if context is not None and context.npcs_in_conversation.contains_player_character():
            return False
        with self.store_.reading() as db:
            scene = self._scene(db)
        return scene is not None and scene.status == "active"

    # ---- 1. the player steps back ----
    def step_back_note(self, text: str, context: Any) -> list[str]:
        if not enabled() or not words.is_step_back(text):
            return []
        npcs = context.npcs_in_conversation
        player = npcs.get_player_character()
        others = [c for c in npcs.get_non_player_characters()]
        if player is None or len(others) < 2:
            return []
        limit = max_participants()
        if len(others) > limit:
            logger.log(23, f"Living World social: step back refused, {len(others)} NPCs present (most {limit} for now)")
            self.lw._hints_to_send.append(f"Too many people to leave talking on their own (at most {limit} for now).")
            return []
        with self.store_.reading() as db:
            from livingworld.store import minors
            kids = [c.name for c in others if minors.is_child(db, self._npc_id(c, context.game_days))]
        if kids:
            logger.log(23, f"Living World social: step back refused, children present ({', '.join(kids)})")
            return []
        self._step_back_pending, self._step_back_sent = True, False
        self.player_name = player.name
        names = prompt._join([c.name for c in others])
        logger.log(23, f"Living World social: {player.name} steps back from {names}")
        return [f"{player.name} steps back to let {names} talk among themselves. Answer {player.name} in a few words "
                f"at most; you will go on talking with each other."]

    def player_turn_keys(self) -> dict[str, Any]:
        """Keys for the player-talk reply: the NPCs have answered, now the game takes the player out."""
        if not self._step_back_pending or self._step_back_sent:
            return {}
        self._step_back_sent = True
        logger.log(23, "Living World social: asking the game to take the player out of the conversation")
        return {KEY_STEP_BACK: True}

    # ---- 2. who is in the conversation now ----
    def participants_changed(self, context: Any, conv_id: int | None) -> None:
        if not enabled() or self.store_ is None:
            return
        npcs = context.npcs_in_conversation
        player_here = npcs.contains_player_character()
        gt = context.game_days
        present = {self._npc_id(c, gt): c for c in npcs.get_non_player_characters()}
        with self.store_.transaction() as db:
            scene = self._scene(db)
            if scene is not None and scene.status != "ended":
                for m in store.members(db, scene.scene_id):
                    if m["npc_id"] not in present:
                        reason = self._leaving.pop(m["name"], None) or "walked_off"
                        store.member_left(db, scene.scene_id, m["npc_id"], reason, gt)
                        logger.log(23, f"Living World social: {m['name']} left scene {scene.scene_id} ({reason})")
                if player_here and scene.status == "active":
                    store.set_status(db, scene.scene_id, "suspended", gt)
                    logger.log(23, f"Living World social: the player joined; scene {scene.scene_id} suspended")
                elif not player_here and scene.status == "suspended":
                    store.set_status(db, scene.scene_id, "active", gt)
                    self._step_back_pending = self._step_back_sent = False
                    logger.log(23, f"Living World social: the player stepped back again; scene {scene.scene_id} resumed")
                return
            if player_here or not self._step_back_sent or len(present) < 2:
                return
            self._step_back_pending = self._step_back_sent = False
            if store.open_scene(db) is not None:
                logger.log(23, "Living World social: another scene is still open; not starting a second one")
                return
            new = store.create(db, conv_id, "step_back", context.location, sorted(present), gt)
        self.scene_id = new.scene_id
        self._recent, self._addressed, self._tag, self._leaving = [], set(), {}, {}
        logger.log(23, f"Living World social: scene {new.scene_id} started in {new.location} with "
                       f"{', '.join(c.name for c in present.values())} (timeline {new.timeline_id})")

    # ---- 3. the next turn ----
    def next_turn(self, context: Any) -> bool | None:
        """None: not a scene turn (leave the conversation to Mantella). False: the scene is over, end the
        conversation. True: a speaker was chosen; generate their line."""
        if self.scene_id is None or context.npcs_in_conversation.contains_player_character():
            return None
        with self.store_.reading() as db:
            scene = self._scene(db)
            active_timeline = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]
        if scene is None or scene.status != "active":
            return None
        reason = self._stop_reason(scene, active_timeline, context)
        if reason:
            self.end(reason, context.game_days)
            return False
        for attempt in range(SILENT_TICKS_TO_END):
            choice = self._choose(scene, context)
            if choice.speaker is not None:
                self._speaker = next(c for c in context.npcs_in_conversation.get_non_player_characters()
                                     if self._npc_id(c, context.game_days) == choice.speaker.npc_id)
                logger.log(23, f"Living World social: scene {scene.scene_id}: {self._speaker.name} speaks"
                               f" (score {choice.scores.get(self._speaker.name)})")
                return True
            with self.store_.transaction() as db:
                ticks = store.silent_tick(db, scene.scene_id)
            logger.log(23, f"Living World social: scene {scene.scene_id}: nobody wants to speak ({ticks} silent)")
            if ticks >= SILENT_TICKS_TO_END:
                break
            if self.pause_seconds:
                time.sleep(self.pause_seconds)
            with self.store_.reading() as db:
                scene = self._scene(db)
        self.end("quiet", context.game_days)
        return False

    def _stop_reason(self, scene: store.Scene, active_timeline: int, context: Any) -> str | None:
        if not enabled():
            return "flag_off"
        if scene.timeline_id != active_timeline:
            return "reload"
        if scene.lines >= max_lines():
            return "cap_lines"
        if store.seconds_since(scene.started_at) >= max_duration_seconds():
            return "cap_time"
        if scene.silent_ticks >= SILENT_TICKS_TO_END:
            return "quiet"
        if len(context.npcs_in_conversation.get_non_player_characters()) < 2:
            return "left"
        return None

    def _choose(self, scene: store.Scene, context: Any) -> scoring.Choice:
        gt = context.game_days
        present = {self._npc_id(c, gt): c for c in context.npcs_in_conversation.get_non_player_characters()}
        with self.store_.reading() as db:
            rows = [m for m in store.members(db, scene.scene_id) if m["npc_id"] in present]
            last = db.execute("SELECT speaker_id, text FROM utterance WHERE conv_id = ? ORDER BY seq DESC LIMIT 1",
                              (scene.conv_id,)).fetchone() if scene.conv_id else None
            last_speaker = last[0] if last and last[0] in present else None
            members = []
            for m in rows:
                mood = moods.carried_over(db, m["npc_id"], gt)
                members.append(scoring.Member(
                    npc_id=m["npc_id"], name=m["name"], traits=social_traits.traits_of(db, m["npc_id"]),
                    mood=mood.score if mood else None, engagement=m["engagement"], lines=m["lines"],
                    addressed=m["npc_id"] in self._addressed, spoke_last=m["npc_id"] == last_speaker,
                    toward_last=_relationship(db, m["npc_id"], last_speaker) if last_speaker
                    and last_speaker != m["npc_id"] else None,
                    topic_hits=_topic_hits(db, m["npc_id"], scene.subject) if scene.subject else 0))
        rng = scoring.seed_for(scene.scene_id, scene.lines, scene.silent_ticks)
        choice = scoring.choose(members, scene.lines, rng)
        if debug():
            logger.log(23, f"Living World social debug: scene {scene.scene_id} line {scene.lines + 1}:"
                           f" scores {choice.scores}; reasons {choice.reasons}")
            with self.store_.transaction() as db:
                for m in members:
                    chosen = choice.speaker is not None and choice.speaker.npc_id == m.npc_id
                    store.trace(db, m.npc_id, f"social scene {scene.scene_id}: " + ("speaks" if chosen else "stays quiet"),
                                {"scene_id": scene.scene_id, "line": scene.lines + 1, "score": choice.scores.get(m.name),
                                 "threshold": scoring.THRESHOLD, "parts": choice.reasons.get(m.name)}, gt)
        return choice

    # ---- 4. the speaker's turn ----
    def turn_plan(self, npcs: list) -> TurnPlan | None:
        speaker = self._speaker
        if speaker is None or self.scene_id is None:
            return None
        speaker = next((c for c in npcs if c.name == speaker.name), None)
        if speaker is None:
            return None
        context = self.lw.context
        gt = context.game_days
        me = self._npc_id(speaker, gt)
        with self.store_.reading() as db:
            scene = self._scene(db)
            mine = next((m for m in store.members(db, self.scene_id) if m["npc_id"] == me), None)
            others, views = [], []
            for c in npcs:
                if c.name == speaker.name:
                    continue
                others.append(c.name)
                views.append(prompt.view_words(c.name, _relationship(db, me, self._npc_id(c, gt))))
        note = prompt.note(speaker.name, self.player_name or "The player", others, views,
                           scene.subject if scene else None, opening=bool(scene and scene.lines == 0),
                           engagement=mine["engagement"] if mine else 0.6)
        self._tag.pop(speaker.name, None)
        return TurnPlan(order=[speaker], notes={speaker.name: note}, system_prompt=self._system_prompt,
                        done=self.turn_done)

    @staticmethod
    def _system_prompt(focused_context: Any, config: Any) -> str:
        actions = [a for a in config.actions if getattr(a, "use_in_radiant", False)]
        return focused_context.generate_system_message(prompt.SCENE_PROMPT, actions)

    def tag_filter(self, character: Any) -> tags.SceneTagFilter:
        name = character.name
        return tags.SceneTagFilter(lambda tag: self._tag.__setitem__(name, tag))

    def turn_done(self, speaker: Any, said: str) -> list[dict]:
        """After the speaker's call. Returns the actions to attach to their last line (a parting line)."""
        self._speaker = None
        if self.scene_id is None:
            return []
        context = self.lw.context
        gt = context.game_days
        me = self._npc_id(speaker, gt)
        tag = self._tag.pop(speaker.name, None)
        npcs = [c for c in context.npcs_in_conversation.get_non_player_characters()]
        with self.store_.transaction() as db:
            current = {m["npc_id"]: m["engagement"] for m in store.members(db, self.scene_id)}
            if not said.strip():
                if me in current:
                    store.set_engagement(db, self.scene_id, {me: scoring.after_pass(current[me])})
                ticks = store.silent_tick(db, self.scene_id)
                logger.log(23, f"Living World social: {speaker.name} "
                               + ("passed" if tag and tag.kind == "pass" else "said nothing") + f" ({ticks} silent)")
                return []
            from livingworld.dialogue import attribution   # spoken to by name, not merely mentioned
            addressed = {self._npc_id(c, gt) for c in attribution.addressed_in(
                said, [c for c in npcs if not attribution.same_speaker(c, speaker)])}
            repeated = scoring.repeats(said, self._recent[-4:])
            subject = tag.arg if tag and tag.kind == "topic" and tag.arg else None
            engagement = scoring.after_line(current, me, addressed, repeated, subject is not None)
            seq = db.execute("SELECT MAX(seq) FROM utterance WHERE conv_id = ?", (self.lw.conv_id,)).fetchone()[0] \
                if self.lw.conv_id is not None else None
            store.line_spoken(db, self.scene_id, me, seq, engagement, subject)
        self._recent.append(said)
        self._addressed = addressed
        logger.log(23, f"Living World social: {speaker.name}: {said}"
                       + (f" [new subject: {subject}]" if subject else "") + (" [repeats]" if repeated else ""))
        if tag and tag.kind == "leave":
            self._leaving[speaker.name] = tag.arg or "bored"
            logger.log(23, f"Living World social: {speaker.name} leaves the scene ({tag.arg or 'bored'})")
            return [{"identifier": LEAVE_ACTION}]
        return []

    # ---- 5. the end ----
    def end(self, reason: str, gt: float | None) -> None:
        if self.scene_id is None or self.store_ is None:
            return
        with self.store_.transaction() as db:
            ended = store.end(db, self.scene_id, reason, gt)
            scene = self._scene(db)
        if ended and scene is not None:
            logger.log(23, f"Living World social: scene {scene.scene_id} ended ({reason}) after {scene.lines} line(s)")
        self.scene_id = None
        self._speaker = None
        self._step_back_pending = self._step_back_sent = False

    def conversation_closed(self, gt: float | None) -> None:
        self._step_back_pending = self._step_back_sent = False
        self.end("conversation_ended", gt)

    def game_loaded(self) -> None:
        """A save was loaded: no scene can carry on, on any timeline."""
        self._step_back_pending = self._step_back_sent = False
        self.scene_id = None
        if self.store_ is None:
            return
        with self.store_.transaction() as db:
            ended = store.end_all_open(db, "reload")
        if ended:
            logger.log(23, f"Living World social: save loaded; ended scene(s) {ended}")


def _relationship(db, from_id: int, to_id: int | None) -> dict | None:
    if to_id is None:
        return None
    cur = db.execute("SELECT * FROM v_relationship WHERE from_id = ? AND to_id = ?", (from_id, to_id))
    row = cur.fetchone()
    if row is None:
        return None
    return {d[0]: row[i] for i, d in enumerate(cur.description)}


def _topic_hits(db, npc_id: int, subject: str) -> int:
    wanted = scoring.words(subject)
    if not wanted:
        return 0
    rows = db.execute("SELECT content FROM v_visible_memory WHERE owner_id = ? ORDER BY occurred_gt DESC LIMIT 200",
                      (npc_id,)).fetchall()
    return sum(1 for (content,) in rows if wanted & scoring.words(content))


def cooldown_ok(db, a: int, b: int, now_gt: float) -> bool:
    """For scenes the radiant tick starts (S3): the pair last shared a scene long enough ago."""
    last = store.pair_last_gt(db, a, b)
    return last is None or (now_gt - last) * 24.0 >= cooldown_hours()
