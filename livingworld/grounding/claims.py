"""Place names the game does not have: recorded as someone's claim, kept attributed, never made into a place.

The Beanery (2026-12-01, Riften Ratway): Dirge, asked where to find people who talk, said "Try the Beanery ...
look for a pair of Nords there". Nothing in Skyrim is called that; the dialogue model made the name up because
nothing in Dirge's prompt named Riften's real taverns. Mjoll then said "The Beanery sounds like a promising place
to start", and Mantella's summary of the conversation wrote "Dirge recommended local taverns, particularly the
Beanery, where regulars often share valuable information", which every later prompt of Dirge's and Mjoll's reads
as a fact about Riften.

What this module does with such a name (``detect.py`` finds it):

1. **Records it as a claim** (``place_claim``, migration 036): who said it, where, in which conversation and
   line, who heard it, and the first time anyone said it (``origin_claim_id``). A repeat by someone else is a
   new row pointing at the origin, so "Mjoll repeated Dirge's tip" is on record and Dirge stays its author.
2. **Tells the dialogue model, privately, on the player's next line**: the speaker learns there is no such place
   (a liar may stand by the lie; an honest speaker should not send anyone there again) and is given the real
   places of that kind in town; everyone else present learns they have only the speaker's word for it.
3. **Keeps it attributed in everything that lasts**: ``annotate`` rewrites a summary paragraph, a memory or a
   gossip report so the name reads "a place Dirge called 'the Beanery' (nobody has found such a place)".

Deliberate deception survives all of this: a lie is still said, still heard and still remembered, as Dirge's
claim. What never happens is the world gaining a tavern because a sentence named one.

Off with ``MANTELLA_LW_GROUNDING=0`` (then nothing is checked, recorded or rewritten).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from livingworld.grounding import detect
from livingworld.grounding.gazetteer import PERSON_TITLES, Gazetteer, gazetteer, norm, world_places

ENV = "MANTELLA_LW_GROUNDING"
INTENTS = ("unknown", "sincere", "lie", "joke", "story")
_DECEPTIVE = {"lie", "story", "joke"}


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() not in {"0", "false", "no", "off"}


@dataclass
class Recorded:
    claim_id: int
    name: str
    key: str
    speaker_id: int
    origin_id: int          # the claim row of whoever said it first (itself when first)
    origin_speaker_id: int
    is_repeat: bool


@dataclass
class LineCheck:
    recorded: list[Recorded] = field(default_factory=list)
    verified: list[str] = field(default_factory=list)
    near: list[tuple[str, str]] = field(default_factory=list)   # (as said, the real place it surely means)


def _timeline(db) -> int:
    row = db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()
    return row[0] if row else 1


def sound(key: str, name: str | None = None, g: Gazetteer | None = None) -> bool:
    """Whether a recorded claim really is a place name. Claims recorded before 2026-12-03 include people
    ("Laila Law-Giver", said by Anuriel) and ordinary words ("the Way", from Ulfric's "the Way of the Voice"); the
    detector no longer makes those, and every reader skips the old rows, so they change nothing and the database
    needs no edit."""
    g = g or gazetteer()
    key = norm(key or "")
    if len(key) < 3 or g.is_person(key) or g.is_not_place(key) or (name and g.is_person(name)):
        return False
    if " " not in key and key in detect.COMMON_WORDS:
        return False
    return True


def known_claim_keys(db) -> dict[str, tuple[int, int, str]]:
    """name_key -> (origin claim id, origin speaker id, name as first said), for unverified names on this timeline."""
    out: dict[str, tuple[int, int, str]] = {}
    for cid, key, sid, name in db.execute(
            "SELECT claim_id, name_key, said_by_id, name FROM v_place_claim WHERE origin_claim_id IS NULL"
            " AND exists_in_game = 0 ORDER BY game_time, claim_id").fetchall():
        if sound(key, name):
            out.setdefault(key, (cid, sid, name))
    return out


def _named(text: str, key: str):
    """The first mention of ``key`` in ``text`` written as a name (its first letter a capital, so "the way" in a
    sentence is not "the Way"), or None. Matched case-blind otherwise ("the beanery" said in lowercase by the
    summary model still needs its capital: Mantella writes names with capitals)."""
    pat = re.compile(rf"(?<![A-Za-z'\"])((?:the\s+)?({re.escape(key)}))(?![A-Za-z])", re.IGNORECASE)
    for m in pat.finditer(text):
        if m.group(2)[:1].isupper():
            return m
    return None


def repeats(text: str, keys) -> list[tuple[str, str]]:
    """(key, name as written) of already-claimed names that ``text`` says again, anywhere in the line
    ("The Beanery sounds like a promising place")."""
    out = []
    for key in keys:
        if not key:
            continue
        m = _named(text, key)
        if m:
            out.append((key, m.group(1)))
    return out


def check_line(db, text: str, speaker_id: int, people: set[str], conv_id: int | None, utt_id: int | None,
               settlement: str | None, heard_by: list[int], game_time: float, g: Gazetteer | None = None,
               source: str = "live") -> LineCheck:
    """Record every unverified place name in one NPC line (new names and repeats of earlier ones)."""
    g = g or gazetteer()
    result = LineCheck()
    if not text:
        return result
    known = known_claim_keys(db)
    found: dict[str, str] = {}
    world = world_places(db)
    for m in detect.find(text, people, g):
        if m.status == "unverified" and m.key in world:
            result.verified.append(m.name)    # a place the Living World itself keeps (an inn room, a camp)
        elif m.status == "unverified":
            found.setdefault(m.key, m.name)
        elif m.status == "near" and m.place is not None:
            result.near.append((m.name, m.place.name))
        else:
            result.verified.append(m.name)
    for key, name in repeats(text, known):
        found.setdefault(key, name)
    fixed = corrections_on_timeline(db)
    for key in [k for k in found if k in fixed]:
        result.near.append((found.pop(key), fixed[key]))   # the player already said what they meant
    if not found:
        return result
    timeline = _timeline(db)
    listeners = sorted({i for i in heard_by if i != speaker_id})
    for key, name in found.items():
        if conv_id is not None and db.execute(
                "SELECT 1 FROM place_claim WHERE conv_id = ? AND said_by_id = ? AND name_key = ?",
                (conv_id, speaker_id, key)).fetchone():
            continue   # said again in the same conversation by the same person: one record is enough
        origin = known.get(key)
        cur = db.execute(
            "INSERT INTO place_claim (timeline_id, name, name_key, settlement, said_by_id, origin_claim_id, conv_id,"
            " utt_id, heard_by_json, source, game_time) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (timeline, name, key, settlement, speaker_id, origin[0] if origin else None, conv_id, utt_id,
             json.dumps(listeners), source, game_time))
        claim_id = cur.lastrowid
        if origin is None:
            known[key] = (claim_id, speaker_id, name)
            origin = known[key]
        result.recorded.append(Recorded(claim_id, name, key, speaker_id, origin[0], origin[1],
                                        is_repeat=origin[0] != claim_id))
    return result


def _quoted(name: str) -> str:
    n = name.strip()
    return f"'{n}'"


def speaker_note(name: str, speaker: str, settlement: str | None, real: list[str], is_repeat: bool,
                 origin_speaker: str | None) -> str:
    where = f" in {settlement}" if settlement else ""
    alts = f" Real places{where} they could name instead: {', '.join(real)}." if real else ""
    if is_repeat and origin_speaker and origin_speaker != speaker:
        return (f"(Note for {speaker} only: {speaker} has never been to or seen {_quoted(name)}; they only have "
                f"{origin_speaker}'s word that it exists. They should speak of it as {origin_speaker}'s tip, not as a "
                f"place they know.{alts})")
    return (f"(Note for {speaker} only: there is no place called {_quoted(name)}{where}; nobody here has heard of "
            f"it. If {speaker} invented it on purpose to mislead, they may stand by the story; otherwise they should "
            f"not send anyone there again and can set it right in their own words.{alts})")


def near_note(said: str, real: str) -> str:
    """Said aloud, so everyone hears it: a misheard or misspelt real place gets its real name."""
    return f"(The place called '{said}' just now is {real}; that is its real name.)"


def listener_note(name: str, listener: str, origin_speaker: str, settlement: str | None) -> str:
    where = f" in {settlement}" if settlement else ""
    return (f"(Note for {listener} only: {listener} has never heard of a place called {_quoted(name)}{where}; "
            f"they have only {origin_speaker}'s word for it. They may ask about it, doubt it, or take it on trust, "
            f"but they do not know it.)")


def real_alternatives(g: Gazetteer, settlement: str | None, limit: int = 5) -> list[str]:
    if not settlement:
        return []
    return [p.name for p in g.venues(settlement, ("inn", "tavern", "shop", "guild", "smithy"), limit)]


# ---- what lasts: summaries, memories, gossip ----
def annotate(text: str, claims: dict[str, str], owner: str | None = None, intents: dict[str, str] | None = None) -> str:
    """Rewrite the first mention of each claimed name so it reads as someone's claim.

    ``claims``: name_key -> who first said it. ``owner``: whose memory this is (their own claim reads "I").
    ``intents``: name_key -> intent ('lie' reads "a place I made up"). A text that already marks the name as a
    claim (quotes around it, or "called") is left alone, so annotating twice changes nothing."""
    if not text or not claims:
        return text
    intents = intents or {}
    out = text
    for key, origin in claims.items():
        if not sound(key):
            continue
        m = _named(out, key)
        if not m:
            continue
        before = out[max(0, m.start() - 20):m.start()].lower()
        prev = re.findall(r"[A-Za-z'\-]+", out[max(0, m.start() - 30):m.start()])
        if prev and norm(prev[-1]) in PERSON_TITLES:
            continue      # "Jarl Laila Law-Giver": a title in front makes it someone's name
        if "called" in before or "'" in out[max(0, m.start() - 1):m.start()] or '"' in out[max(0, m.start() - 1):m.start()]:
            continue
        said = m.group(1)
        mine = owner is not None and norm(owner) == norm(origin)
        if mine and intents.get(key) in _DECEPTIVE:
            phrase = f"a place I made up, '{said}'"
        elif mine:
            phrase = f"a place I called '{said}' (nobody has found such a place)"
        elif intents.get(key) in _DECEPTIVE:
            phrase = f"a place {origin} called '{said}' (made up by {origin})"
        else:
            phrase = f"a place {origin} called '{said}' (nobody has found such a place)"
        out = out[:m.start()] + phrase + out[m.end():]
    return out


_ANNOTATED = re.compile(
    r"a place (?:I|[^'()\n]{1,80}?) called '([^'\n]{1,80}?)' \((?:nobody has found such a place|made up by [^()\n]{1,80}?)\)"
    r"|a place I made up, '([^'\n]{1,80}?)'")


def unannotate(text: str, keep=None) -> str:
    """Undo ``annotate`` for names that are not places after all: "Jarl a place Anuriel called 'Laila Law-Giver'
    (nobody has found such a place)" reads "Jarl Laila Law-Giver" again. ``keep(name) -> bool`` says which
    annotations are right and stay (default: every name ``sound`` accepts, like the Beanery)."""
    if not text or "a place" not in text:
        return text
    keep = keep or (lambda name: sound(norm(name), name))

    def put_back(m: re.Match) -> str:
        name = m.group(1) or m.group(2)
        return m.group(0) if keep(name) else name
    return _ANNOTATED.sub(put_back, text)


def claims_for_conversation(db, conv_id: int) -> tuple[dict[str, str], dict[str, str]]:
    """(name_key -> who first said it, name_key -> their intent) for the unverified names said in a conversation."""
    names: dict[str, str] = {}
    intents: dict[str, str] = {}
    for key, origin_name, intent in db.execute(
            "SELECT c.name_key, n.display_name, COALESCE(o.intent, c.intent) FROM place_claim c"
            " LEFT JOIN place_claim o ON o.claim_id = c.origin_claim_id"
            " JOIN npc n ON n.npc_id = COALESCE(o.said_by_id, c.said_by_id)"
            " WHERE c.conv_id = ? AND c.exists_in_game = 0 AND NOT EXISTS (SELECT 1 FROM v_place_correction k"
            " WHERE k.heard_key = c.name_key) ORDER BY c.claim_id", (conv_id,)).fetchall():
        if not sound(key):
            continue
        names.setdefault(key, origin_name)
        intents.setdefault(key, intent)
    return names, intents


def claims_on_timeline(db) -> tuple[dict[str, str], dict[str, str]]:
    names: dict[str, str] = {}
    intents: dict[str, str] = {}
    for key, origin_name, intent in db.execute(
            "SELECT c.name_key, n.display_name, c.intent FROM v_place_claim c JOIN npc n ON n.npc_id = c.said_by_id"
            " WHERE c.origin_claim_id IS NULL AND c.exists_in_game = 0 ORDER BY c.game_time, c.claim_id").fetchall():
        if not sound(key):
            continue
        names.setdefault(key, origin_name)
        intents.setdefault(key, intent)
    return names, intents


def corrections_on_timeline(db) -> dict[str, str]:
    """heard_key -> the real name the player said they meant, on this timeline."""
    out: dict[str, str] = {}
    for key, meant in db.execute("SELECT heard_key, meant FROM v_place_correction ORDER BY game_time, corr_id").fetchall():
        out[key] = meant
    return out


def apply_corrections(text: str, corrections: dict[str, str]) -> str:
    """Every mention of a misheard name the player corrected reads as the real name."""
    if not text or not corrections:
        return text
    out = text
    for key, meant in corrections.items():
        out = re.sub(rf"(?<![A-Za-z'])(?:the\s+)?{re.escape(key)}(?![A-Za-z])", meant, out, flags=re.IGNORECASE)
    return out


def record_correction(db, heard: str, meant: str, spelled: str | None, conv_id: int | None, game_time: float,
                      utt_id: int | None = None) -> int:
    """The player said ``heard`` was a mishearing of ``meant``: keep the correction (on this timeline), so the misheard
    name is never kept as a place anyone made up, and rewrite it in this conversation's stored lines (the raw text
    stays in utterance.raw_text). Returns how many stored lines were rewritten."""
    from livingworld.memory import corrections
    key = norm(heard)
    if not key or key == norm(meant):
        return 0
    db.execute("INSERT INTO place_correction (timeline_id, heard, heard_key, meant, spelled, conv_id, utt_id, game_time)"
               " VALUES (?,?,?,?,?,?,?,?)", (_timeline(db), heard, key, meant, spelled, conv_id, utt_id, game_time))
    if conv_id is None:
        return 0
    fixed = {key: meant}
    rewritten = 0
    for uid, text in db.execute("SELECT utt_id, text FROM v_utterance WHERE conv_id = ? ORDER BY utt_id",
                                (conv_id,)).fetchall():
        new = apply_corrections(text or "", fixed)
        if new != text:
            try:
                corrections.correct(db, uid, new, source="player_confirmed",
                                    note=f"grounding: the player said '{heard}' was a mishearing of {meant}")
                rewritten += 1
            except ValueError:
                pass
    return rewritten


def correction_note(player: str, heard: str, meant: str, spelled: str | None) -> str:
    """Said aloud, so everyone present hears it."""
    spelt = f" (spelled {'-'.join(spelled)})" if spelled else ""
    return (f"({player} corrects a misheard name: not '{heard}' but {meant}{spelt}. '{heard}' was a mishearing, not a "
            f"place anyone made up; call it {meant} from now on.)")


def hud_ask(heard: str, real: str | None) -> str:
    """The in-game prompt after the player named a place the game does not have."""
    if real:
        return f'[Place] Did you mean {real}? If "{heard}" is wrong, say "I meant {real}".'
    return f'[Place] "{heard}" is not a known place. Misheard? Say "I meant" and spell it.'


def hud_done(heard: str, meant: str) -> str:
    return f"[Place] Corrected: {meant} (not {heard})."


def set_intent(db, conv_id: int, speaker_id: int, name: str, intent: str) -> int:
    """The speaker's own memory extraction says why they named the place. Returns rows changed."""
    intent = (intent or "").strip().lower()
    if intent not in INTENTS:
        return 0
    return db.execute("UPDATE place_claim SET intent = ? WHERE conv_id = ? AND said_by_id = ? AND name_key = ?",
                      (intent, conv_id, speaker_id, norm(name))).rowcount


def rescan_existing(db, g: Gazetteer | None = None) -> int:
    """After a new scan of the installed game: claims whose name now exists (a mod added it) are marked so."""
    g = g or gazetteer()
    changed = 0
    for cid, name in db.execute("SELECT claim_id, name FROM place_claim WHERE exists_in_game = 0").fetchall():
        if g.find(name):
            db.execute("UPDATE place_claim SET exists_in_game = 1 WHERE claim_id = ?", (cid,))
            changed += 1
    return changed


def backfill(db, g: Gazetteer | None = None, limit: int = 20000) -> int:
    """One pass over NPC lines spoken before this existed (the Dec 1 Beanery among them), so old names are on
    record too. Reads only lines after the stored cursor; returns claims written."""
    g = g or gazetteer()
    row = db.execute("SELECT last_utt_id FROM place_claim_scan WHERE id = 1").fetchone()
    last = row[0] if row else 0
    rows = db.execute(
        "SELECT u.utt_id, u.conv_id, u.speaker_id, u.text, u.game_time, u.timeline_id, c.location FROM utterance u"
        " JOIN npc n ON n.npc_id = u.speaker_id AND n.is_player = 0 JOIN conversation c ON c.conv_id = u.conv_id"
        " WHERE u.utt_id > ? ORDER BY u.utt_id LIMIT ?", (last, limit)).fetchall()
    if not rows:
        if row is None:
            db.execute("INSERT INTO place_claim_scan (id, last_utt_id) VALUES (1, ?)", (last,))
        return 0
    people = detect.people_keys(r[0] for r in db.execute("SELECT display_name FROM npc").fetchall())
    written = 0
    for utt_id, conv_id, speaker_id, text, gt, timeline_id, location in rows:
        if db.execute("SELECT 1 FROM place_claim WHERE utt_id = ?", (utt_id,)).fetchone():
            continue
        heard = [r[0] for r in db.execute("SELECT npc_id FROM participant WHERE conv_id = ?", (conv_id,)).fetchall()]
        known = {k: v for k, v in _known_any_timeline(db, timeline_id).items()}
        found: dict[str, str] = {}
        for m in detect.find(text or "", people, g):
            if m.status == "unverified":
                found.setdefault(m.key, m.name)
        for key, name in repeats(text or "", known):
            found.setdefault(key, name)
        for key, name in found.items():
            if db.execute("SELECT 1 FROM place_claim WHERE conv_id = ? AND said_by_id = ? AND name_key = ?",
                          (conv_id, speaker_id, key)).fetchone():
                continue
            origin = known.get(key)
            db.execute(
                "INSERT INTO place_claim (timeline_id, name, name_key, settlement, said_by_id, origin_claim_id,"
                " conv_id, utt_id, heard_by_json, source, game_time) VALUES (?,?,?,?,?,?,?,?,?, 'backfill', ?)",
                (timeline_id, name, key, g.settlement_for(location or "") if location else None, speaker_id,
                 origin[0] if origin else None, conv_id, utt_id,
                 json.dumps(sorted({h for h in heard if h != speaker_id})), gt))
            written += 1
    db.execute("INSERT INTO place_claim_scan (id, last_utt_id) VALUES (1, ?) ON CONFLICT(id) DO UPDATE"
               " SET last_utt_id = excluded.last_utt_id", (rows[-1][0],))
    return written


def _known_any_timeline(db, timeline_id: int) -> dict[str, tuple[int, int, str]]:
    out: dict[str, tuple[int, int, str]] = {}
    for cid, key, sid, name in db.execute(
            "SELECT claim_id, name_key, said_by_id, name FROM place_claim WHERE origin_claim_id IS NULL"
            " AND timeline_id = ? ORDER BY game_time, claim_id", (timeline_id,)).fetchall():
        if sound(key, name):
            out.setdefault(key, (cid, sid, name))
    return out
