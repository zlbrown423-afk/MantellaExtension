"""The player's words at the steward's desk. Plain patterns, no model; nothing happens without a spoken yes.

With the steward (or the Jarl) in the conversation the player can: ask what petitions are waiting, ask about the
treasury, decide a petition ("approve the farmers' request", "fund the repairs", "petition 3, option two"), refer one
to the Jarl ("put it to the Jarl"), send someone else to see to a decision ("have Hrongar see to it"), and accept the
post when the steward offers it. A decision, a referral or accepting the post is first put to the player as a
question shown in the game ("Decide petition 3: ... ? Say yes or no."); the next line's yes records it, a no drops it,
and anything else lets the question lapse after two lines. The notes returned tell the dialogue model what the engine
did, so the NPC voices that and nothing else.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from livingworld.governance import core
from livingworld.governance import data as D
from livingworld.governance import decisions as DC
from livingworld.governance import petitions as P
from livingworld.governance import post as POST
from livingworld.governance import treasury as T

PATIENCE = 2

_YES = re.compile(r"^\W*(?:yes|yeah|yea|yep|aye|sure|ok|okay|alright|all right|correct|confirm(?:ed)?|indeed|of course|"
                  r"do it|so be it|make it so|agreed|i do|i will|i accept)\b", re.I)
_NO = re.compile(r"^\W*(?:no|nay|nope|cancel|don'?t|do not|wait|never ?mind|not yet|hold on|stop)\b", re.I)
_LIST = re.compile(r"\b(?:petitions?|requests?|what(?:'s| is) on (?:my|the|your) desk|court business|anything (?:for me|to decide)|"
                   r"what needs deciding|any (?:business|matters))\b", re.I)
_TREASURY = re.compile(r"\b(?:treasury|coffers|how much gold|our funds|the books|the accounts|money (?:left|in))\b", re.I)
_REFER = re.compile(r"\b(?:refer|put|take|send|bring|pass)\b[^.?!]{0,30}\b(?:to|before) (?:the )?jarl\b|\blet the jarl (?:decide|rule)\b|"
                    r"\bthe jarl should decide\b", re.I)
_ACCEPT = re.compile(r"\b(?:i(?:'ll| will)? accept|i(?:'ll| will) take|i(?:'d| would) be honou?red|i(?:'ll| will) serve)\b"
                     r"[^.?!]{0,40}\b(?:post|position|office|clerk|role|job|offer)\b|\baccept the (?:post|position|office|offer)\b", re.I)
_DECIDE = re.compile(r"\b(?:approve|grant|fund|refuse|deny|decline|reject|delay|postpone|pay|send|compensate|levy|hear|"
                     r"disperse|move|patch|put it off|repair|i decide|my decision|option)\b", re.I)
_ASSIGN = re.compile(r"\b(?:have|let|send|get|assign(?: it| this| the \w+)? to)\s+([A-Z][\w'-]+(?: [A-Z][\w'-]+)?)"
                     r"(?:[^.?!]{0,30}\b(?:see to|handle|deal with|take care of|look after|do) (?:it|that|this))?", re.I)
_NUMBER = re.compile(r"\b(?:petition|number|request|no\.?)\s*#?\s*(\d+)\b|#\s*(\d+)\b", re.I)
_OPTION = re.compile(r"\boption\s*(?:number\s*)?(\d+|one|two|three|first|second|third)\b|\bthe (first|second|third) option\b", re.I)
_ORD = {"one": 1, "two": 2, "three": 3, "first": 1, "second": 2, "third": 3}
_STOP = {"the", "a", "an", "of", "to", "and", "for", "near", "their", "them", "they", "in", "on", "at", "is", "are", "be",
         "with", "from", "that", "this", "asks", "ask", "help", "court", "petition", "request", "city", "whiterun"}


@dataclass
class Question:
    kind: str                  # decide | refer | accept
    petition_id: int | None
    option_key: str | None
    text: str
    waited: int = 0


@dataclass
class Desk:
    """One per conversation: the open question and what to show the player."""
    question: Question | None = None
    notices: list[str] = field(default_factory=list)
    appointed: bool = False    # the post was accepted in this conversation: hand over the ledger

    def take_notices(self) -> list[str]:
        out, self.notices = self.notices, []
        return out

    def ask(self, q: Question) -> None:
        self.question = q
        self.notices.append(q.text)

    # ---- reading the player's line ----
    def player_said(self, db, text: str, present: dict[int, str], gt: float, conv_id: int | None = None) -> list[str]:
        """``present``: npc_id -> role ('steward', 'jarl', ...) of court officials in the conversation."""
        text = (text or "").strip()
        if not text:
            return []
        player = core.player_id(db)
        if player is None:
            return []
        name = core.name_of(db, player, "the player")
        if self.question is not None:
            out = self._answer(db, text, player, name, gt, conv_id)
            if out is not None:
                return out
        if not ({"steward", "jarl"} & set(present.values())):
            return []
        notes: list[str] = []
        post = POST.post(db, player)
        if post.status == "none" and "steward" in present.values() and _ACCEPT.search(text):
            if POST.eligible_for_offer(db, player):
                self.ask(Question("accept", None, None, "Become Clerk of the Court under the steward? Say yes or no."))
                return [f"{name} wants to accept the post of Clerk of the Court. The game is asking {name} to confirm; "
                        f"it is not settled until they say yes."]
            return [f"{name} asks for a post at court, but the steward has none to offer them yet: the Jarl does not know "
                    f"them well enough. Say so in your own way."]
        if _TREASURY.search(text):
            bal = T.balance(db, gt)
            notes.append(f"The court's treasury, from the ledger: {bal} gold, about {T.reserve_weeks(db, gt):.0f} weeks of the "
                         f"court's costs ({D.weekly_expense()} gold a week in wages and upkeep). Use these numbers only.")
        waiting = P.waiting(db)
        referral = bool(_REFER.search(text))
        deciding = referral or bool(_DECIDE.search(text)) or bool(_NUMBER.search(text))
        if _LIST.search(text) and not deciding:
            notes.append(self._listing(db, waiting, name, post, gt))
            return notes
        m = _ASSIGN.search(text)
        if m and not deciding and post.active:
            note = self._reassign(db, m.group(1), name, gt)
            if note:
                return notes + [note]
        if not deciding or not waiting:
            return notes
        if not post.active:
            return notes + [f"{name} is not the Clerk of the Court" + (" (suspended)" if post.status == "suspended" else "")
                            + ": they cannot decide petitions. The steward decides them. Say so plainly."]
        p = self._which(text, [w for w in waiting if w.state == "open"])
        if p is None:
            opens = [w for w in waiting if w.state == "open"]
            if len(opens) > 1:
                return notes + [f"{name} wants to decide a petition but did not say which: ask them which one (by number). "
                                + self._listing(db, waiting, name, post, gt)]
            return notes
        key = self._option(text, p, referral)
        if key is None:
            return notes + [f"{name} spoke of petition {p.petition_id} but did not say which option. Ask them. " + P.text(p)]
        o = p.option(key)
        if referral:
            self.ask(Question("refer", p.petition_id, key, f"Refer petition {p.petition_id} to the Jarl, recommending: "
                                                         f"{o['label']}? Say yes or no."))
            return notes + [f"{name} wants to put petition {p.petition_id} to the Jarl. The game is asking them to confirm."]
        auth = DC.authorise(db, p, key, player)
        if not auth.allowed:
            if auth.category == "C":
                self.ask(Question("refer", p.petition_id, key, f"That is beyond your authority. Refer petition {p.petition_id}"
                                                             f" to the Jarl, recommending: {o['label']}? Say yes or no."))
                return notes + [f"{name} cannot decide that alone ({auth.reason}). The steward should say so and suggest "
                                f"putting it to the Jarl; the game is asking {name} whether to refer it."]
            return notes + [f"That cannot be done: {auth.reason}."]
        cost = f" ({o['cost']} gold)" if o["cost"] > 0 else f" (brings in {-o['cost']} gold)" if o["cost"] < 0 else ""
        self.ask(Question("decide", p.petition_id, key, f"Decide petition {p.petition_id}: {o['label']}{cost}? Say yes or no."))
        return notes + [f"{name} is about to decide petition {p.petition_id}: {o['label']}. The game is asking them to "
                        f"confirm; it is not recorded until they say yes."]

    def _answer(self, db, text: str, player: int, name: str, gt: float, conv_id: int | None) -> list[str] | None:
        q = self.question
        if _YES.search(text):
            self.question = None
            if q.kind == "accept":
                POST.appoint(db, player, gt)
                self.appointed = True
                return [f"{name} is now Clerk of the Court, under the steward. Petitions will come to the steward's desk "
                        f"and {name} may decide those within {POST.post(db, player).limit} gold; larger ones go to the Jarl. "
                        f"The steward hands {name} the Court Ledger."]
            p = P.get(db, q.petition_id)
            if p is None:
                return []
            if q.kind == "refer":
                ok, msg = DC.refer(db, p, q.option_key, gt)
                return [f"{'Recorded' if ok else 'Not recorded'}: petition {p.petition_id} {msg}." +
                        (" The Jarl will rule on it by the end of the day." if ok else "")]
            ok, msg = DC.player_decides(db, p, q.option_key, gt, conv_id)
            return [f"{'Recorded' if ok else 'Not recorded'}: petition {p.petition_id} {msg}." +
                    (" The steward has entered it in the ledger." if ok else "")]
        if _NO.search(text):
            self.question = None
            return [f"{name} changed their mind: nothing was decided."]
        q.waited += 1
        if q.waited >= PATIENCE:
            self.question = None
        return None

    def _listing(self, db, waiting: list[P.Petition], name: str, post: POST.Post, gt: float) -> str:
        if not waiting:
            return "No petitions are waiting at the steward's desk (from the ledger). Do not invent any."
        parts = []
        for p in waiting[:4]:
            if p.state == "referred":
                parts.append(f"Petition {p.petition_id} from {p.petitioner_name} is with the Jarl.")
            else:
                days = max(0, int(round(p.expires_gt - gt)))
                parts.append(P.text(p) + (f" It lapses in about {days} day(s)." if days else " It lapses today."))
        more = f" ({len(waiting) - 4} more waiting.)" if len(waiting) > 4 else ""
        auth = (f" {name} may decide up to {post.limit} gold alone; more goes to the Jarl." if post.active else "")
        return "Petitions waiting at the steward's desk (from the ledger; mention only these): " + " ".join(parts) + more + auth

    def _which(self, text: str, opens: list[P.Petition]) -> P.Petition | None:
        if not opens:
            return None
        m = _NUMBER.search(text)
        if m:
            n = int(m.group(1) or m.group(2))
            return next((p for p in opens if p.petition_id == n), None)
        words = {w for w in re.findall(r"[a-z']+", text.lower()) if w not in _STOP and len(w) > 2}
        best, score = None, 0
        for p in opens:
            have = {w for w in re.findall(r"[a-z']+", f"{p.petitioner_name} {p.subject}".lower()) if w not in _STOP and len(w) > 2}
            s = len(words & have)
            if s > score:
                best, score = p, s
        if best is not None:
            return best
        return opens[0] if len(opens) == 1 else None

    def _option(self, text: str, p: P.Petition, referral: bool) -> str | None:
        m = _OPTION.search(text)
        if m:
            raw = (m.group(1) or m.group(2) or "").lower()
            n = int(raw) if raw.isdigit() else _ORD.get(raw)
            if n and 1 <= n <= len(p.options):
                return p.options[n - 1]["key"]
        low = text.lower()
        best, length = None, 0
        for o in p.options:
            for w in o["words"]:
                if re.search(r"\b" + re.escape(w.lower()) + r"\b", low) and len(w) > length:
                    best, length = o["key"], len(w)
        if best is None and referral:
            costly = [o for o in p.options if o["cost"] > 0]
            return costly[0]["key"] if costly else None
        return best

    def _reassign(self, db, who: str, name: str, gt: float) -> str | None:
        first = who.split()[0].lower()
        if first in ("him", "her", "them", "someone", "the", "it"):
            return None
        mine = [a for a in DC.open_assignments(db)]
        if not mine:
            return None
        match = [r for r in db.execute("SELECT npc_id, display_name FROM npc WHERE is_player = 0").fetchall()
                 if r[1].lower().split()[0] == first or r[1].lower() == who.lower()]
        if len(match) != 1:
            return None
        a = mine[-1]
        if DC.reassign(db, a["assignment_id"], match[0][0], gt):
            return (f"{name} gave the task '{a['summary']}' to {match[0][1]} instead of {a['npc_name']}. Recorded; it is not "
                    f"done yet.")
        return None
