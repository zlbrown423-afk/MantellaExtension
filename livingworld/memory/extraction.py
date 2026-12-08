"""Per-NPC memory extraction: after a conversation, each NPC who took part gets their own facts
and memories, written from their own point of view.

One AI call per NPC, never one shared summary, so Hod's rows can only hold what Hod heard.
Every fact the model returns must point at a real line in the conversation, said by the person
the model claims said it; anything else is dropped. That is what stops invented facts (asking
Gerdur for the player's sister's name must not create a "sister" row).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from livingworld.memory import provenance
from livingworld.memory.settings import memory_boost_enabled
from livingworld.store.world_store import WorldStore
from src import utils

logger = utils.get_logger()


def place_claims_mod():
    try:
        from livingworld.grounding import claims
        return claims
    except ImportError:
        return None

# (system prompt, user prompt) -> model reply text
Complete = Callable[[str, str], "str | None"]

SYSTEM_PROMPT = """You maintain the memory of one character in Skyrim, {owner}.
You read a conversation {owner} took part in and record only what {owner} now knows or remembers.

Return JSON only, with this shape:
{{"memories": [{{"text": "<one sentence, first person, as {owner}>", "importance": <0.0 to 1.0>}}],
 "facts": [{{"about": "<name>", "predicate": "<short_snake_case>", "value": "<short value>", "said_by": "<name>", "line": <line number>}}],
 "reports": [{{"about": "<name>", "did": "<short past-tense phrase>", "valence": <-1.0 to 1.0>, "said_by": "<name>", "line": <line number>}}]}}

Rules:
- A fact is a lasting personal detail about a named person: age, hometown, family, job, likes, fears, plans, and so on.
- Not facts: what someone is doing or feeling right now, or yes/no states (reporting in, finished a drill, shift
  was quiet, on probation). Leave those to the memories.
- "about" is the person the detail belongs to. "I talked to Hoda, the barkeeper" says Hoda is a barkeeper, not
  the speaker; if that person is not in the list, leave the fact out.
- "line" is the number of the line where the fact was said, and "said_by" is who said that line.
- Only record facts that were actually stated. Never guess. A question is not a fact.
- "about" must be one of: {names}.
- Facts {owner} states about themselves count too (about = said_by = {owner}).
{routine_rule}
- Memories are what {owner} would remember about this conversation, at most 3. Be specific: names, places,
  promises, plans, requests, what was agreed and how {owner} felt ("Titus promised to bring me timber tomorrow",
  not "we had a conversation"). Importance: 0.2 small talk, 0.5 useful, 0.8 something {owner} will not forget.
- A report is someone other than {owner} telling {owner} what a person did: a past action, not an opinion or a plan.
  Not a report: anything that happened in this conversation itself, or that {owner} saw or took part in; that
  belongs in the memories, as something {owner} was there for.
  "did" continues the person's name, e.g. "helped Gerdur carry timber" or "stole a sweetroll from Lucan".
  "valence" is how well it reflects on that person (-1 very badly, 1 very well). "about" may be anyone named,
  present or not, but never {owner}. Only record reports that were actually said; at most 3.
"""

USER_PROMPT = """Conversation at {location}. People present: {names}.

{transcript}

Return the JSON for {owner}."""


# grounding/claims.py: the owner's own invented place names, and why they said them (no extra AI call)
PLACE_SECTION = """
- These place names were said in this conversation, but no such place exists in the game: {places}.
  Add "place_claims": [{{"place": "<name>", "said_by": "<name>", "intent": "sincere" | "lie" | "joke" | "story"}}]
  for the ones {owner} said: "lie" or "story" if {owner} made the place up on purpose (to mislead or to spin a tale),
  "joke" if in jest, "sincere" if {owner} meant it as real advice. In memories, write such a place only as something
  someone claimed ("Dirge told us to try a place he called the Beanery"), never as a real place.
"""


# yes/no values are moment-to-moment states ("is_reporting_in: true"), not lasting personal details
_PASSING_VALUES = {"true", "false", "yes", "no", "none", "null", "n/a", "unknown"}


# social scenes (livingworld/social/scenes): how the owner's view of each other NPC changed, line-cited
IMPRESSION_SECTION = """
- {owner} spent part of this conversation talking with {others} while the player was not there. If something said
  there really changed how {owner} feels about one of them, add "impressions": [{{"of": "<name>", "line": <line number>,
  "why": "<a few words>", "affinity": <-0.08 to 0.08>, "trust": <...>, "respect": <...>, "admiration": <...>,
  "suspicion": <...>}}] with only the dimensions that changed. "line" is the line that caused it (said by {owner} or
  by that person). Most conversations change nothing: an empty list is normal. Merely talking, or politeness, is not
  a reason; a shared interest, a revelation, an insult, a real disagreement or real kindness can be.
"""
IMPRESSION_DIMENSIONS = ("affinity", "trust", "respect", "admiration", "suspicion")
IMPRESSION_CAP = 0.08
IMPRESSION_REASON = "social_scene conv {conv_id}"


@dataclass
class Line:
    seq: int
    utt_id: int
    speaker_id: int
    speaker: str
    text: str


@dataclass
class ExtractionResult:
    facts_added: int = 0
    reports_added: int = 0
    evidence: int = 0
    facts_skipped: int = 0
    memories_added: int = 0
    diplomacy: int = 0          # diplomatic statements recorded (livingworld/diplomacy), scribe only
    commitments: int = 0        # commitment steps written (social/commitments.py)
    impressions: int = 0        # relationship changes from a social scene (social/scenes)
    rejected: list[str] = field(default_factory=list)


def normalize_predicate(predicate: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", predicate.strip().lower()).strip("_")


def parse_reply(reply: str | None) -> dict[str, Any]:
    """Pull the JSON object out of a model reply (tolerates code fences and chatter around it).

    A reply cut off part way (a length limit) or with trailing commas is mended where it can be: everything
    up to the last complete entry is kept, so one cut-off memory does not throw away the whole reply."""
    if not reply:
        raise ValueError("empty extraction reply")
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0:
        raise ValueError(f"no JSON object in extraction reply: {reply[:200]!r}")
    data = None
    if end > start:
        try:
            data = json.loads(reply[start:end + 1])
        except json.JSONDecodeError:
            data = None
    if data is None:
        data = _mend(reply[start:])
        if data is None:
            raise ValueError(f"extraction reply is not valid JSON: {reply[:200]!r}")
        logger.log(23, "Living World: mended a cut-off or malformed extraction reply")
    if not isinstance(data, dict):
        raise ValueError("extraction reply is not a JSON object")
    for key in ("facts", "memories", "reports"):
        if not isinstance(data.get(key), list):
            data[key] = []
    # some models give memories as plain sentences instead of {"text": ...}
    data["memories"] = [{"text": m} if isinstance(m, str) else m for m in data["memories"]]
    return data


def _mend(text: str) -> Any:
    """Best effort for a broken JSON object: drop trailing commas, then cut back to the last complete
    value and close whatever is still open."""
    text = re.sub(r",\s*([}\]])", r"\1", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # walk the text once, remembering where each value inside a container ended and what was open there
    stack: list[str] = []
    cuts: list[tuple[int, str]] = []
    in_string = escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack:
                break
            stack.pop()
            if not stack:
                try:
                    return json.loads(text[:i + 1])
                except json.JSONDecodeError:
                    break
            cuts.append((i + 1, "".join(reversed(stack))))
    for cut, closing in reversed(cuts[-60:]):
        candidate = re.sub(r",\s*([}\]])", r"\1", text[:cut] + closing)
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


def _as_int(value: Any) -> int | None:
    try:
        return int(str(value).strip().strip("[]"))
    except (TypeError, ValueError):
        return None


def _line_saying(heard: list[Line], speaker_id: int, value: str, claimed: Any) -> Line | None:
    """The model gave the wrong line number: find a line by that speaker that actually holds the value
    (nearest to the line it named). Nothing is accepted that the speaker did not say."""
    words = [w for w in re.findall(r"[a-z0-9']+", value.lower()) if len(w) > 2 or w.isdigit()]
    if not words:
        return None
    near = _as_int(claimed)
    matches = [l for l in heard if l.speaker_id == speaker_id
               and all(re.search(rf"\b{re.escape(w)}", l.text.lower()) for w in words)]
    if not matches:
        return None
    return min(matches, key=lambda l: abs(l.seq - near) if near is not None else 0)


class Extractor:
    def __init__(self, store: WorldStore, complete: Complete) -> None:
        self.store = store
        self.complete = complete

    # ---- reading the conversation ----
    def lines(self, conv_id: int) -> list[Line]:
        rows = self.store.query(
            "SELECT u.seq, u.utt_id, u.speaker_id, n.display_name, u.text FROM v_utterance u"
            " JOIN npc n ON n.npc_id = u.speaker_id WHERE u.conv_id = ? ORDER BY u.seq", (conv_id,))
        return [Line(*row) for row in rows]

    def participants(self, conv_id: int) -> list[tuple[int, str, bool]]:
        rows = self.store.query(
            "SELECT n.npc_id, n.display_name, n.is_player FROM participant p JOIN npc n ON n.npc_id = p.npc_id"
            " WHERE p.conv_id = ? ORDER BY p.joined_seq, n.npc_id", (conv_id,))
        return [(r[0], r[1], bool(r[2])) for r in rows]

    def heard_by(self, conv_id: int, npc_id: int, lines: list[Line]) -> list[Line]:
        """Only the lines spoken while this NPC was in the conversation."""
        row = self.store.query("SELECT joined_seq, left_seq FROM participant WHERE conv_id = ? AND npc_id = ?",
                               (conv_id, npc_id))
        joined, left = row[0]
        return [l for l in lines if l.seq > joined and (left is None or l.seq <= left)]

    def source_time(self, conv_id: int, game_time: float | None) -> float | None:
        """The game time that what is learnt from this conversation carries: never earlier than the conversation
        itself or its last line. A save load during or just before the extraction can leave the conversation
        closed at an earlier game time (the loaded save's), and a memory stamped with that time would show on
        the loaded timeline although it was said on the branch the player left (2026-11-23 audit, memory 636)."""
        row = self.store.query("SELECT c.started_gt, MAX(u.game_time) FROM conversation c"
                               " LEFT JOIN utterance u ON u.conv_id = c.conv_id WHERE c.conv_id = ?", (conv_id,))
        times = [t for t in (game_time, *(row[0] if row else ())) if t is not None]
        return max(times) if times else game_time

    # ---- one NPC ----
    def extract_for(self, conv_id: int, owner_id: int, backfill: bool = False) -> ExtractionResult:
        all_lines = self.lines(conv_id)
        people = self.participants(conv_id)
        names = {npc_id: name for npc_id, name, _ in people}
        owner = names[owner_id]
        heard = self.heard_by(conv_id, owner_id, all_lines)
        if not heard:
            return ExtractionResult()
        location, game_time = self.store.query(
            "SELECT location, COALESCE(ended_gt, started_gt) FROM conversation WHERE conv_id = ?", (conv_id,))[0]
        game_time = self.source_time(conv_id, game_time)

        transcript = "\n".join(f"[{l.seq}] {l.speaker}: {l.text}" for l in heard)
        name_list = ", ".join(names.values())
        from livingworld.memory import routine
        from livingworld.social import commitments
        system = SYSTEM_PROMPT.format(owner=owner, names=name_list,
                                      routine_rule=routine.EXTRACTION_RULE if routine.enabled() else "")
        if commitments.enabled() and any(is_player for _, _, is_player in people):
            system += commitments.EXTRACTION_SECTION.format(owner=owner)
        scribe = not backfill and self._diplomacy_scribe(conv_id, owner_id, people, all_lines)
        if scribe:   # one NPC's call per political conversation also reads the politics (no extra AI call)
            from livingworld.diplomacy import extract as dip_extract
            system += dip_extract.section()
        ev_matters, ev_complaints = ([], False) if backfill else self._evidence_in_play(owner_id, people)
        if ev_matters or ev_complaints:   # an investigation in the room: statements (livingworld/evidence)
            from livingworld.evidence import extract as ev_extract
            player_name = next((n for _, n, is_player in people if is_player), None)
            system += ev_extract.section(owner, ev_matters, ev_complaints, player_name)
        scene_others = [] if backfill else self._scene_others(conv_id, owner_id, people)
        if scene_others:
            system += IMPRESSION_SECTION.format(owner=owner, others=", ".join(scene_others))
        place_names, place_intents = self._place_claims(conv_id)
        if place_names:
            system += PLACE_SECTION.format(owner=owner, places=", ".join(f"'{k}' (said by {v})" for k, v in place_names.items()))
        user = USER_PROMPT.format(location=location, names=name_list, transcript=transcript, owner=owner)
        reply = self.complete(system, user)
        try:
            data = parse_reply(reply)
        except ValueError as e:
            if not memory_boost_enabled():
                raise
            # ask once more straight away instead of waiting for the job retry, which would get the same reply
            logger.log(23, f"Living World: extraction reply for {owner} was not usable ({e}); asking again")
            reply = self.complete(system, user + "\n\nYour last reply was not valid JSON. Reply with one short,"
                                                  " complete JSON object only, with no other text.")
            data = parse_reply(reply)
        if backfill:
            data["reports"] = []   # old news is not passed on again as if it were fresh gossip
        if place_names:
            place_intents = self._apply_place_intents(conv_id, owner_id, data, names, place_intents)
        result = self.apply(conv_id, owner_id, data, heard, names, location, game_time,
                            places=(place_names, place_intents))
        if scribe:
            self._apply_diplomacy(conv_id, data, heard, names, location, game_time, result)
        if scene_others:
            self._apply_impressions(conv_id, owner_id, data, heard, names, scene_others, game_time, result)
        if ev_matters or ev_complaints:
            self._apply_evidence(conv_id, owner_id, data, heard, names, people, location, game_time, result)
        return result

    # ---- social scenes: impressions of the other NPCs (livingworld/social/scenes) ----
    def _scene_others(self, conv_id: int, owner_id: int, people: list[tuple[int, str, bool]]) -> list[str]:
        """The other NPC members of a social scene this conversation carried, when the owner was one."""
        try:
            with self.store.reading() as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'social_scene'").fetchone():
                    return []
                rows = db.execute(
                    "SELECT DISTINCT m.npc_id FROM social_scene s JOIN social_scene_member m ON m.scene_id = s.scene_id"
                    " WHERE s.conv_id = ? AND s.lines > 0", (conv_id,)).fetchall()
        except Exception:
            logger.exception("Living World: could not read the social scene; leaving impressions out")
            return []
        members = {r[0] for r in rows}
        if owner_id not in members:
            return []
        return [name for npc_id, name, is_player in people if npc_id in members and npc_id != owner_id and not is_player]

    def _apply_impressions(self, conv_id: int, owner_id: int, data: dict[str, Any], heard: list[Line],
                           names: dict[int, str], others: list[str], game_time: float,
                           result: ExtractionResult) -> None:
        """Line-cited, capped relationship changes from the owner's own reading of the scene. Written once per
        conversation and person: a retried job finds its earlier rows and adds nothing."""
        items = data.get("impressions")
        if not isinstance(items, list) or not items:
            return
        by_seq = {l.seq: l for l in heard}
        by_name = {name.lower(): npc_id for npc_id, name in names.items()}
        allowed = {by_name[n.lower()] for n in others if n.lower() in by_name}
        reason_prefix = IMPRESSION_REASON.format(conv_id=conv_id)
        try:
            with self.store.transaction() as db:
                timeline = db.execute("SELECT timeline_id FROM conversation WHERE conv_id = ?", (conv_id,)).fetchone()[0]
                mem = db.execute(
                    "SELECT m.mem_id FROM memory m JOIN memory_source s ON s.mem_id = m.mem_id JOIN utterance u"
                    " ON u.utt_id = s.utt_id WHERE m.owner_id = ? AND u.conv_id = ? ORDER BY m.mem_id DESC LIMIT 1",
                    (owner_id, conv_id)).fetchone()
                done: set[int] = set()
                for item in items:
                    if not isinstance(item, dict):
                        result.rejected.append(f"malformed impression: {item}")
                        continue
                    other = by_name.get(str(item.get("of", "")).strip().lower())
                    line = by_seq.get(_as_int(item.get("line")))
                    if other is None or other not in allowed:
                        result.rejected.append(f"impression of someone not in the scene: {item}")
                        continue
                    if line is None or line.speaker_id not in (owner_id, other):
                        result.rejected.append(f"impression not tied to a line by {names[owner_id]} or {names[other]}: {item}")
                        continue
                    deltas = {}
                    for dim in IMPRESSION_DIMENSIONS:
                        try:
                            value = float(item.get(dim) or 0.0)
                        except (TypeError, ValueError):
                            continue
                        value = max(-IMPRESSION_CAP, min(IMPRESSION_CAP, value))
                        if abs(value) >= 0.005:
                            deltas[dim] = round(value, 3)
                    if not deltas or other in done:
                        continue
                    if db.execute("SELECT 1 FROM relationship_change WHERE from_id = ? AND to_id = ? AND reason LIKE ?",
                                  (owner_id, other, reason_prefix + ":%")).fetchone():
                        continue   # this conversation's impression of them was already written (a retried job)
                    db.execute("INSERT OR IGNORE INTO relationship (from_id, to_id, status, updated_gt) VALUES (?,?,?,?)",
                               (owner_id, other, "acquaintance", game_time))
                    why = re.sub(r"\s+", " ", str(item.get("why") or "")).strip()[:120]
                    db.execute("INSERT INTO relationship_change (timeline_id, from_id, to_id, deltas_json, cause_mem_id,"
                               " reason, game_time) VALUES (?,?,?,?,?,?,?)",
                               (timeline, owner_id, other, json.dumps(deltas), mem[0] if mem else None,
                                f"{reason_prefix}: line {line.seq}" + (f": {why}" if why else ""), game_time))
                    done.add(other)
                    result.impressions += 1
                    logger.log(23, f"Living World social: {names[owner_id]}'s view of {names[other]} changed {deltas}"
                                   f" (line {line.seq}{': ' + why if why else ''})")
        except Exception:
            logger.exception("Living World: could not record scene impressions; the memories were kept")

    # ---- statements for an investigation (livingworld/evidence) ----
    def _evidence_in_play(self, owner_id: int, people: list[tuple[int, str, bool]]) -> tuple[list, bool]:
        try:
            from livingworld.evidence import enabled as evidence_enabled
            if not evidence_enabled():
                return [], False
            from livingworld.evidence import extract as ev_extract
            with self.store.reading() as db:
                return (ev_extract.matters_in_play(db, owner_id, people),
                        ev_extract.can_take_complaints(db, owner_id, people))
        except Exception:
            logger.exception("Living World: could not check for investigations; leaving them out")
            return [], False

    def _apply_evidence(self, conv_id: int, owner_id: int, data: dict[str, Any], heard: list[Line],
                        names: dict[int, str], people: list[tuple[int, str, bool]], location: str, game_time: float,
                        result: ExtractionResult) -> None:
        if not data.get("evidence") and not data.get("complaints"):
            return
        from livingworld.evidence import extract as ev_extract
        by_seq = {l.seq: l for l in heard}
        try:
            with self.store.transaction() as db:
                done = ev_extract.apply(db, conv_id, owner_id, data, by_seq, names, people, location, game_time,
                                        result.rejected)
            result.evidence = done["statements"] + done["retractions"] + done["complaints"]
            if result.evidence:
                logger.log(23, f"Living World evidence: {names.get(owner_id)}: {done['statements']} statement(s), "
                               f"{done['retractions']} retraction(s), {done['complaints']} complaint(s)")
        except Exception:
            logger.exception("Living World: could not record evidence; the memories were kept")

    # ---- diplomacy (livingworld/diplomacy): one scribe per political conversation ----
    def _diplomacy_scribe(self, conv_id: int, owner_id: int, people: list[tuple[int, str, bool]],
                          lines: list[Line]) -> bool:
        from livingworld.diplomacy import diplomacy_enabled
        if not diplomacy_enabled():
            return False
        try:
            from livingworld.diplomacy import extract as dip_extract
            if dip_extract.scribe(self.store, conv_id, people, lines) != owner_id:
                return False
            with self.store.reading() as db:
                return dip_extract.is_political(" ".join(l.text for l in lines), [p[0] for p in people], db)
        except Exception:
            logger.exception("Living World: could not decide whether to read diplomacy; leaving it out")
            return False

    def _apply_diplomacy(self, conv_id: int, data: dict[str, Any], heard: list[Line], names: dict[int, str],
                         location: str, game_time: float, result: ExtractionResult) -> None:
        from livingworld.diplomacy import extract as dip_extract
        from livingworld.diplomacy import record as dip_record
        items = dip_extract.items_from(data)
        if not items:
            return
        try:
            with self.store.transaction() as db:
                done = dip_record.record(db, conv_id, items, heard, names, location, game_time)
            result.diplomacy = done.statements
            logger.log(23, f"Living World diplomacy: conversation {conv_id}: {done.statements} statement(s), "
                           f"{done.positions} position change(s), {done.claims} claim(s)"
                           + (f"; {', '.join(done.changes)}" if done.changes else "")
                           + (f"; {done.duplicates} already recorded" if done.duplicates else ""))
            for reason in done.rejected:
                logger.log(23, f"Living World diplomacy: dropped an item: {reason}")
        except Exception:
            logger.exception("Living World: could not record diplomacy; the memories were kept")

    # ---- writing what the model returned, after checking it ----
    def apply(self, conv_id: int, owner_id: int, data: dict[str, Any], heard: list[Line],
              names: dict[int, str], location: str, game_time: float,
              places: tuple[dict[str, str], dict[str, str]] | None = None) -> ExtractionResult:
        result = ExtractionResult()
        if places is None:
            places = self._place_claims(conv_id)
        self._places_now = places
        by_name = {name.lower(): npc_id for npc_id, name in names.items()}
        by_seq = {l.seq: l for l in heard}

        with self.store.transaction() as db:
            timeline = db.execute("SELECT timeline_id FROM conversation WHERE conv_id = ?", (conv_id,)).fetchone()[0]
            for fact in data.get("facts") or []:
                try:
                    about = by_name.get(str(fact.get("about", "")).strip().lower())
                    said_by = by_name.get(str(fact.get("said_by", "")).strip().lower())
                    predicate = normalize_predicate(str(fact.get("predicate", "")))
                    value = str(fact.get("value", "")).strip()
                    line = by_seq.get(_as_int(fact.get("line")))
                except (TypeError, ValueError, AttributeError):
                    result.rejected.append(f"malformed: {fact}")
                    continue
                if about is None or said_by is None or not predicate or not value:
                    result.rejected.append(f"unknown person or empty field: {fact}")
                    continue
                if value.lower() in _PASSING_VALUES:
                    result.rejected.append(f"a passing state, not a lasting detail: {fact}")
                    continue
                if (line is None or line.speaker_id != said_by) and said_by is not None and memory_boost_enabled():
                    line = _line_saying(heard, said_by, value, fact.get("line"))
                if line is None or line.speaker_id != said_by:
                    result.rejected.append(f"not said on that line by {fact.get('said_by')}: {fact}")
                    continue
                if said_by == owner_id and about != owner_id:
                    # the owner telling others something: nothing new for the owner to learn
                    result.facts_skipped += 1
                    continue
                origin = "self" if about == owner_id else "told"
                told_by = None if origin == "self" else said_by
                parent = None
                if told_by is not None and told_by != about:
                    # second-hand: link to the teller's own copy, if they have one
                    row = db.execute(
                        "SELECT know_id FROM knowledge WHERE holder_id = ? AND subject_id = ? AND predicate = ?"
                        " AND superseded_by IS NULL ORDER BY know_id DESC LIMIT 1",
                        (told_by, about, predicate)).fetchone()
                    parent = row[0] if row else None
                existing = db.execute(
                    "SELECT know_id, value, learned_gt FROM knowledge WHERE holder_id = ? AND subject_id = ? AND predicate = ?"
                    " AND superseded_by IS NULL AND timeline_id = ?", (owner_id, about, predicate, timeline)).fetchone()
                if existing and existing[1].lower() == value.lower():
                    result.facts_skipped += 1
                    continue
                if existing and existing[2] is not None and game_time is not None and existing[2] > game_time:
                    result.facts_skipped += 1   # an older conversation (a late or backfilled job) never overrides newer news
                    continue
                cur = db.execute(
                    "INSERT INTO knowledge (timeline_id, holder_id, subject_id, predicate, value, origin, told_by_id,"
                    " parent_know_id, source_utt_id, learned_gt) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (timeline, owner_id, about, predicate, value, origin, told_by, parent, line.utt_id, game_time))
                if existing:
                    db.execute("UPDATE knowledge SET superseded_by = ? WHERE know_id = ?", (cur.lastrowid, existing[0]))
                result.facts_added += 1

            from livingworld.memory import routine
            for memory in (data.get("memories") or [])[:3]:
                text = str(memory.get("text") or memory.get("memory") or memory.get("content") or "").strip() if isinstance(memory, dict) else ""
                if not text:
                    continue
                if places[0]:   # grounding/claims.py: an invented place reads as someone's claim, never as a place
                    text = place_claims_mod().annotate(text, places[0], names.get(owner_id), places[1])
                if routine.enabled():
                    # memory/routine.py: a plain follow/wait/dismiss is state, not a memory; a repeat is not new
                    if routine.is_routine(text):
                        result.rejected.append(f"routine companion mechanics, kept as state: {text}")
                        continue
                    if routine.repeats(db, owner_id, text, game_time):
                        result.rejected.append(f"says what a recent memory already says: {text}")
                        continue
                duplicate = db.execute(
                    "SELECT 1 FROM memory m JOIN memory_source s ON s.mem_id = m.mem_id JOIN utterance u ON u.utt_id = s.utt_id"
                    " WHERE m.owner_id = ? AND m.content = ? AND u.conv_id = ?", (owner_id, text, conv_id)).fetchone()
                if duplicate:
                    continue
                try:
                    importance = min(1.0, max(0.0, float(memory.get("importance", 0.5))))
                except (TypeError, ValueError):
                    importance = 0.5
                about_ids = sorted({l.speaker_id for l in heard if l.speaker_id != owner_id})
                cur = db.execute(
                    "INSERT INTO memory (timeline_id, owner_id, kind, content, about_ids_json, location, occurred_gt,"
                    " importance, created_by) VALUES (?,?,?,?,?,?,?,?,'extraction')",
                    (timeline, owner_id, "episodic", text, json.dumps(about_ids), location, game_time, importance))
                db.execute("INSERT INTO memory_source (mem_id, utt_id) VALUES (?, ?)", (cur.lastrowid, heard[-1].utt_id))
                result.memories_added += 1

        self._apply_reports(conv_id, owner_id, data, by_seq, names, location, game_time, result)
        self._apply_commitments(conv_id, owner_id, data, by_seq, game_time, result)
        for reason in result.rejected:
            logger.log(23, f"Living World: dropped a fact for {names[owner_id]}: {reason}")
        return result

    # ---- reports about other people become claims that can spread (livingworld/social) ----
    def _apply_reports(self, conv_id: int, owner_id: int, data: dict[str, Any], by_seq: dict[int, Line], names: dict[int, str],
                       location: str, game_time: float, result: ExtractionResult) -> None:
        from livingworld.social import claims
        from livingworld.store.minors import is_child
        by_name = {name.lower(): npc_id for npc_id, name in names.items()}
        with self.store.transaction() as db:
            # the conversation's own timeline, not the active one: the job can run after a save load has started
            # a new timeline, and gossip from a conversation the loaded save never had must not land on it
            timeline = db.execute("SELECT timeline_id FROM conversation WHERE conv_id = ?", (conv_id,)).fetchone()[0]
            if is_child(db, owner_id):
                return
            for report in (data.get("reports") or [])[:3]:
                try:
                    said_by = by_name.get(str(report.get("said_by", "")).strip().lower())
                    about_name = str(report.get("about", "")).strip()
                    did = " ".join(str(report.get("did", "")).split())[:160]
                    places = getattr(self, "_places_now", ({}, {}))
                    if places[0]:   # gossip keeps the place as the teller's claim (grounding/claims.py)
                        did = place_claims_mod().annotate(did, places[0], None, places[1])[:240]
                    valence = max(-1.0, min(1.0, float(report.get("valence", 0))))
                    line = by_seq.get(int(report.get("line")))
                except (TypeError, ValueError, AttributeError):
                    result.rejected.append(f"malformed report: {report}")
                    continue
                about = by_name.get(about_name.lower()) or self._named(db, about_name)
                if said_by is None or about is None or not did:
                    result.rejected.append(f"report with unknown person or nothing said: {report}")
                    continue
                if line is None or line.speaker_id != said_by or said_by == owner_id or about == owner_id:
                    result.rejected.append(f"report not said on that line by someone else: {report}")
                    continue
                if is_child(db, about) or is_child(db, said_by):
                    continue
                if provenance.enabled():
                    there = provenance.listener_was_there(db, owner_id, about, did, conv_id, game_time)
                    if there is not None:
                        # memory/provenance.py rule 2: they heard the subject do it themselves; not hearsay
                        result.rejected.append(f"report of something {names.get(owner_id)} was there for "
                                               f"(line {there}): {report}")
                        continue
                if db.execute("SELECT 1 FROM v_claim_knowledge WHERE holder_id = ? AND subject_id = ? AND act = 'reported'"
                              " AND lower(detail) = lower(?)", (owner_id, about, did)).fetchone():
                    continue
                from livingworld.evidence import custody
                if custody.enabled() and custody.already_holds(db, owner_id, about, did, names):
                    continue   # the same news in other words: hearing it again is not new evidence (E0)
                magnitude = round(0.3 + 0.5 * abs(valence), 3)
                teller_copy = custody.teller_copy(db, said_by, about, did, names) if custody.enabled() else None
                if teller_copy is not None:
                    # the teller passes on what they hold: one claim, with its chain of custody (E0, gap G1)
                    claim = {"claim_id": teller_copy["claim_id"], "subject_id": about, "act": teller_copy["act"],
                             "object_id": teller_copy["object_id"], "valence": teller_copy["valence"]}
                    claims.hear(db, timeline, owner_id, said_by, claim, teller_copy["know_id"],
                                teller_copy["believed"], magnitude, game_time, utt_id=line.utt_id)
                    result.reports_added += 1
                    continue
                claim_id = db.execute(
                    "INSERT INTO claim (timeline_id, subject_id, act, detail, valence, magnitude, location, game_time)"
                    " VALUES (?,?,?,?,?,?,?,?)", (timeline, about, "reported", did, valence, magnitude, location,
                                                  game_time)).lastrowid
                claim = {"claim_id": claim_id, "subject_id": about, "act": "reported", "object_id": None,
                         "valence": valence}
                claims.hear(db, timeline, owner_id, said_by, claim, None, 1.0, magnitude, game_time,
                            utt_id=line.utt_id)
                result.reports_added += 1

    # ---- invented place names (grounding/claims.py) ----
    def _place_claims(self, conv_id: int) -> tuple[dict[str, str], dict[str, str]]:
        claims = place_claims_mod()
        if claims is None or not claims.enabled():
            return {}, {}
        try:
            with self.store.reading() as db:
                return claims.claims_for_conversation(db, conv_id)
        except Exception:   # an older database without migration 035
            return {}, {}

    def _apply_place_intents(self, conv_id: int, owner_id: int, data: dict[str, Any], names: dict[int, str],
                             intents: dict[str, str]) -> dict[str, str]:
        """The owner's own extraction says whether they made a place up on purpose; only their own claims count."""
        claims = place_claims_mod()
        items = data.get("place_claims")
        if not isinstance(items, list):
            return intents
        out = dict(intents)
        owner = names.get(owner_id, "").lower()
        with self.store.transaction() as db:
            for item in items[:5]:
                if not isinstance(item, dict) or str(item.get("said_by", "")).strip().lower() != owner:
                    continue
                place, intent = str(item.get("place", "")), str(item.get("intent", "")).strip().lower()
                if claims.set_intent(db, conv_id, owner_id, place, intent):
                    from livingworld.grounding.gazetteer import norm
                    out[norm(place)] = intent
                    logger.log(23, f"Living World grounding: {names.get(owner_id)} named '{place}' as {intent}")
        return out

    # ---- what the owner agreed to do with the player (social/commitments.py) ----
    def _apply_commitments(self, conv_id: int, owner_id: int, data: dict[str, Any], by_seq: dict[int, Line],
                           game_time: float, result: ExtractionResult) -> None:
        from livingworld.social import commitments
        items = data.get("commitments")
        if not commitments.enabled() or not items:
            return
        with self.store.transaction() as db:
            timeline = db.execute("SELECT timeline_id FROM conversation WHERE conv_id = ?", (conv_id,)).fetchone()[0]
            player = db.execute("SELECT p.npc_id FROM participant p JOIN npc n ON n.npc_id = p.npc_id"
                                " WHERE p.conv_id = ? AND n.is_player = 1 LIMIT 1", (conv_id,)).fetchone()
            written = commitments.apply(db, timeline, owner_id, player[0] if player else None, items, by_seq, conv_id,
                                        game_time, result.rejected)
        result.commitments = written

    def _is_child(self, npc_id: int) -> bool:
        from livingworld.store.minors import is_child
        with self.store.transaction() as db:
            return is_child(db, npc_id)

    @staticmethod
    def _named(db, name: str) -> int | None:
        """An NPC not in the conversation, by name, only if the name is unambiguous."""
        rows = db.execute("SELECT npc_id FROM npc WHERE lower(display_name) = lower(?) AND is_player = 0", (name,)).fetchall()
        return rows[0][0] if len(rows) == 1 else None

    # ---- the whole conversation ----
    def extract_conversation(self, conv_id: int, backfill: bool = False) -> dict[str, ExtractionResult]:
        results = {}
        for npc_id, name, is_player in self.participants(conv_id):
            if is_player or self._is_child(npc_id):
                continue   # children are left out of Living World memory
            results[name] = self.extract_for(conv_id, npc_id, backfill)
            r = results[name]
            logger.log(23, f"Living World: {name} learned {r.facts_added} facts and {r.memories_added} memories"
                           f" from conversation {conv_id}")
        return results
