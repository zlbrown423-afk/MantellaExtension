"""Reasons to write: deterministic rules over what the world recorded in one period (since, until].

An occasion is never "the relationship reached a number": each one names something that happened, and the sender
must plausibly know of it (they took part or witnessed it, it touches their own court or hold, or it is public
political news that has had time to travel). ``decide.py`` then judges whether this person, as they are, writes.

Every source reads optional tables (diplomacy 030, intel 038, governance 040) only when they exist, so an install
without them still runs the rest. Nothing here writes to the database.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from livingworld.courier import model as M

NEWS_DAYS_OTHER_COURT = 1.5      # public political news from another court reaches a figure after this
NEWS_DAYS_OWN_HOLD = 0.25        # news from the sender's own hold
NEWS_DAYS_ELSEWHERE = 1.0
ADVICE_AGE_DAYS = 2.0            # the player's advice must be this old before events can overtake it
REPORT_WAIT_DAYS = 1.0           # a report not handed over in person by then goes by courier
COMMITMENT_QUIET_DAYS = 5.0
ABSENCE_DAYS = 21.0
ABSENCE_REPEAT_DAYS = 30.0
SIGNIFICANT = ("proposal", "position", "refusal", "commitment", "invitation", "opposition", "support", "condition",
               "retraction")
ADVICE_KINDS = ("proposal", "position", "support", "opposition", "condition", "disagreement", "agreement")
ISSUE_WORDS = {"ceasefire": "a ceasefire", "alliance": "an alliance against the Thalmor",
               "concordat": "the White-Gold Concordat", "meeting": "a meeting of the two sides",
               "negotiation": "talks between the two sides", "empire": "the Empire", "stormcloaks": "the Stormcloaks",
               "thalmor": "the Thalmor"}


@dataclass
class Occasion:
    sender_id: int
    kind: str                       # political_move | advice_revisit | advice_challenge | territory | invitation |
                                    # report | commitment | absence | court_warning | camp_lost | scenario
    key: str                        # stable per sender: never a second letter for it
    categories: tuple[str, ...]     # preferred first; decide.py takes the first the relationship allows
    subject: str                    # public: what the letter is about
    private_note: str               # the sender's own reason, for their prompt only
    gt: float                       # when it happened
    urgency: int | None = None      # None: the category's default
    topic_key: str = ""
    weight: float = 0.0             # added to the category's weight (how pressing the reason is)
    event_id: int | None = None
    meeting_place: str | None = None
    link_kind: str | None = None
    link_id: int | None = None
    letter_text: str | None = None  # a ready-made body (a report written by its author)
    owed: bool = False              # the letter is owed whatever the sender feels (an invitation, a report)
    facts: dict = field(default_factory=dict)


def _issue(issue: str | None) -> str:
    return ISSUE_WORDS.get(issue or "", (issue or "the war").replace("_", " "))


def _figures(db) -> list[tuple[str, int, str, str | None]]:
    """(key, npc_id, faction, circle) for every political figure Living World has met."""
    try:
        from livingworld.diplomacy import figures as F
    except Exception:
        return []
    out = []
    for f in F.figures():
        npc = F.npc_for(db, f)
        if npc is not None:
            out.append((f.key, npc, f.faction, f.circle))
    return out


def _met(db, sender: int, player: int, min_familiarity: float = 0.15) -> bool:
    return M.relation(db, sender, player)["familiarity"] >= min_familiarity or M.last_talk(db, sender, player) is not None


def political_moves(db, player: int, since: float, until: float) -> list[Occasion]:
    """A public political move by one figure reaches another figure who knows the player."""
    if not M.table_exists(db, "v_dip_statement"):
        return []
    figs = _figures(db)
    if not figs:
        return []
    by_npc = {npc: (key, faction, circle) for key, npc, faction, circle in figs}
    out = []
    marks = ",".join("?" * len(SIGNIFICANT))
    rows = db.execute(
        f"SELECT * FROM v_dip_statement WHERE audience = 'public' AND modality IN ('asserted','conditional')"
        f" AND kind IN ({marks}) AND game_time > ? - {NEWS_DAYS_OTHER_COURT} AND game_time <= ?"
        f" ORDER BY game_time, stmt_id", (*SIGNIFICANT, since, until)).fetchall()
    for st in rows:
        speaker = st["subject_id"]
        if speaker == player or speaker not in by_npc:
            continue
        s_key, s_faction, s_circle = by_npc[speaker]
        for key, npc, faction, circle in figs:
            if npc == speaker or not _met(db, npc, player):
                continue
            delay = 0.0 if circle and circle == s_circle else NEWS_DAYS_OTHER_COURT
            heard = st["game_time"] + delay
            if not since < heard <= until:
                continue
            speaker_name = M.name_of(db, speaker)
            assess = M.relation(db, speaker, player)["familiarity"] >= 0.2 or M.last_talk(db, speaker, player) is not None
            note = (f"{speaker_name} has publicly {st['summary'].rstrip('.')} (on {_issue(st['issue'])}). You have not "
                    f"settled your own answer, and you want {M.name_of(db, player)}'s judgement on it, in private.")
            if assess:
                note += f" They have dealt with {speaker_name} themselves: ask what they make of {speaker_name}."
            rival = faction != s_faction
            out.append(Occasion(
                npc, "political_move", f"pol:{st['stmt_id']}", ("counsel", "political"),
                f"{speaker_name}'s {st['kind']} on {_issue(st['issue'])}", note, heard,
                topic_key=f"issue:{st['issue']}", weight=0.15 if rival else 0.05,
                meeting_place=None, facts={"stmt_id": st["stmt_id"], "speaker": speaker_name, "issue": st["issue"],
                                           "kind": st["kind"], "rival": rival}))
    return out


def _stance_of(db, npc: int, issue: str) -> float | None:
    if M.table_exists(db, "v_political_position"):
        row = db.execute("SELECT value FROM v_political_position WHERE npc_id = ? AND dimension = ?"
                         " ORDER BY CASE layer WHEN 'personal' THEN 0 ELSE 1 END LIMIT 1", (npc, issue)).fetchone()
        if row:
            return float(row[0])
    try:
        from livingworld.diplomacy import figures as F
        f = F.figure_of(db, npc)
        if f and issue in f.personal:
            return float(f.personal[issue][0])
    except Exception:
        pass
    return None


def advice_overtaken(db, player: int, since: float, until: float) -> list[Occasion]:
    """Advice the player gave a figure, and a later move on the same issue by someone else: the figure revisits it,
    or challenges it when they never agreed."""
    if not M.table_exists(db, "v_dip_statement"):
        return []
    marks = ",".join("?" * len(ADVICE_KINDS))
    advice = db.execute(
        f"SELECT * FROM v_dip_statement WHERE speaker_id = ? AND subject_id = ? AND target_id IS NOT NULL"
        f" AND kind IN ({marks}) AND game_time <= ? ORDER BY game_time, stmt_id",
        (player, player, *ADVICE_KINDS, until - ADVICE_AGE_DAYS)).fetchall()
    out = []
    for a in advice:
        figure = a["target_id"]
        if not M.may_write(db, figure):
            continue
        later = db.execute(
            "SELECT * FROM v_dip_statement WHERE issue = ? AND subject_id NOT IN (?, ?) AND game_time > ?"
            " AND game_time > ? AND game_time <= ? AND audience = 'public' ORDER BY game_time, stmt_id LIMIT 1",
            (a["issue"], player, figure, a["game_time"] + ADVICE_AGE_DAYS, since, until)).fetchone()
        if later is None:
            continue
        own = _stance_of(db, figure, a["issue"])
        challenge = (own is not None and a["stance"] is not None and own * a["stance"] < 0
                     and abs(own - a["stance"]) >= 0.6)
        days = M.name_of(db, player)
        days_ago = max(1, int(round(until - a["game_time"])))
        if challenge:
            note = (f"{days_ago} days ago {days} counselled you: {a['summary'].rstrip('.')}. You never agreed, and now "
                    f"{M.name_of(db, later['subject_id'])} has {later['summary'].rstrip('.')}. Challenge their counsel "
                    f"to their face; you still respect them enough to argue it out.")
            kind = "advice_challenge"
        else:
            note = (f"{days_ago} days ago {days} counselled you: {a['summary'].rstrip('.')}. Now "
                    f"{M.name_of(db, later['subject_id'])} has {later['summary'].rstrip('.')}. You want to know whether "
                    f"they still hold to their advice.")
            kind = "advice_revisit"
        out.append(Occasion(figure, kind, f"adv:{a['stmt_id']}:{later['stmt_id']}", ("counsel", "political"),
                            f"your counsel on {_issue(a['issue'])}", note, max(later["game_time"], since + 1e-6),
                            topic_key=f"issue:{a['issue']}", weight=0.2,
                            facts={"advice_stmt": a["stmt_id"], "later_stmt": later["stmt_id"], "challenge": challenge}))
    return out


def territory_moves(db, player: int, since: float, until: float) -> list[Occasion]:
    """Camps taken, lost or cleared. Figures who care about the Thalmor hear of a Thalmor move; anyone who saw a camp
    the player's Wardens held fall writes at once."""
    out = []
    rows = db.execute("SELECT * FROM v_visible_event WHERE type LIKE 'territory.%' AND game_time > ? - ?"
                      " AND game_time <= ? ORDER BY game_time, event_id",
                      (since, NEWS_DAYS_OTHER_COURT, until)).fetchall()
    figs = _figures(db)
    for ev in rows:
        try:
            p = json.loads(ev["payload_json"] or "{}")
        except ValueError:
            continue
        place = p.get("location_name") or p.get("location_key") or ev["location"] or "a camp"
        before, after = p.get("owner_before"), p.get("owner_after")
        hold = M.hold_of(place) or M.hold_of(ev["location"])
        if before == "wardens" and after not in (None, "wardens"):
            for (w,) in db.execute("SELECT npc_id FROM event_witness WHERE event_id = ? ORDER BY npc_id", (ev["event_id"],)):
                if w == player or not M.may_write(db, w) or not since < ev["game_time"] <= until:
                    continue
                out.append(Occasion(
                    w, "camp_lost", f"ter:{ev['event_id']}", ("emergency", "warning"),
                    f"the fall of {place}",
                    f"You saw {place}, held by the Plains Wardens, fall to {after}. {M.name_of(db, player)} must know at once.",
                    ev["game_time"], urgency=4, topic_key=f"place:{p.get('location_key') or place}", weight=0.3,
                    event_id=ev["event_id"], meeting_place=place, facts={"place": place, "after": after}))
        if after != "thalmor" and before != "thalmor":
            continue
        for key, npc, faction, _circle in figs:
            if faction == "thalmor" or not _met(db, npc, player):
                continue
            regard = _stance_of(db, npc, "thalmor")
            if regard is None or regard > -0.4:
                continue
            prof = M.profile(db, npc)
            delay = NEWS_DAYS_OWN_HOLD if hold and prof.hold == hold else NEWS_DAYS_ELSEWHERE
            heard = ev["game_time"] + delay
            if not since < heard <= until:
                continue
            took = after == "thalmor"
            what = f"the Thalmor have taken {place}" if took else f"the Thalmor have been driven from {place}"
            note = (f"Word has reached you that {what}. You want {M.name_of(db, player)} to know what you mean to do about "
                    f"it, and you want their read on the ground there.")
            cats = ("military_dispatch", "political") if prof.authority in ("commander", "ruler") else ("warning", "political")
            out.append(Occasion(npc, "territory", f"ter:{ev['event_id']}", cats, f"news of {place}", note, heard,
                                urgency=3 if took else 2, topic_key=f"place:{p.get('location_key') or place}",
                                weight=0.15 if took else 0.0, event_id=ev["event_id"],
                                facts={"place": place, "took": took}))
    return out


def invitations(db, player: int, since: float, until: float) -> list[Occasion]:
    """A diplomatic invitation to the player that nobody has carried yet (dip_invitation still 'pending')."""
    if not M.table_exists(db, "v_dip_invitation"):
        return []
    out = []
    for inv in db.execute("SELECT i.*, m.venue, m.purpose FROM v_dip_invitation i JOIN v_dip_meeting m"
                          " ON m.meeting_id = i.meeting_id WHERE i.invitee_id = ? AND i.status = 'pending'"
                          " AND m.status IN ('proposed','agreed') AND i.invited_gt <= ?", (player, until)).fetchall():
        sender = inv["invited_by_id"]
        if not M.may_write(db, sender):
            continue
        venue = inv["venue"] or "a place to be agreed"
        purpose = (inv["purpose"] or "").strip()
        out.append(Occasion(
            sender, "invitation", f"inv:{inv['inv_id']}", ("diplomatic_invitation",),
            f"a meeting at {venue}" + (f" ({purpose})" if purpose else ""),
            f"You invited {M.name_of(db, player)} to a meeting at {venue}" + (f" about {purpose}" if purpose else "")
            + ". You are waiting for their answer.", max(inv["invited_gt"], since + 1e-6),
            topic_key=f"meeting:{inv['meeting_id']}", meeting_place=venue, link_kind="dip_invitation",
            link_id=inv["inv_id"], owed=True, facts={"meeting_id": inv["meeting_id"]}))
    return out


def reports(db, player: int, since: float, until: float) -> list[Occasion]:
    """An intel or court report owed to the player whose author has not seen them: it goes by courier."""
    if not M.table_exists(db, "v_report_delivery"):
        return []
    out = []
    for r in db.execute("SELECT r.* FROM v_report r WHERE r.recipient_id = ? AND r.created_gt <= ?"
                        " AND NOT EXISTS (SELECT 1 FROM v_report_delivery d WHERE d.report_id = r.report_id)"
                        " ORDER BY r.created_gt, r.report_id", (player, until - REPORT_WAIT_DAYS)).fetchall():
        author = r["author_id"]
        talked = M.last_talk(db, author, player)
        if not M.may_write(db, author) or (talked is not None and talked >= r["created_gt"]):
            continue
        urgent = 2
        try:
            items = json.loads(r["items_json"] or "[]")
            if items and M.table_exists(db, "v_intel_item"):
                marks = ",".join("?" * len(items))
                top = db.execute(f"SELECT MAX(priority) FROM v_intel_item WHERE intel_id IN ({marks})", items).fetchone()[0]
                urgent = 3 if (top or 0) >= 3 else 2
        except (ValueError, TypeError):
            pass
        out.append(Occasion(author, "report", f"rep:{r['report_id']}", ("warning",),
                            "a report", "You sent your report by courier, since you could not hand it over yourself.",
                            max(r["created_gt"] + REPORT_WAIT_DAYS, since + 1e-6), urgency=urgent,
                            topic_key=f"report:{r['report_id']}", weight=0.2, link_kind="report", link_id=r["report_id"],
                            letter_text=r["text"], owed=True))
    return out


def commitments(db, player: int, since: float, until: float) -> list[Occasion]:
    """Something an NPC agreed with the player has gone quiet: they write to ask where it stands."""
    if not M.table_exists(db, "commitment"):
        return []
    out = []
    for c in db.execute(
            "SELECT c.* FROM commitment c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id"
            " AND c.created_gt <= s.cutoff_gt WHERE c.leader_id = ? AND c.created_gt <= ?",
            (player, until - COMMITMENT_QUIET_DAYS)).fetchall():
        last = db.execute("SELECT x.kind FROM commitment_change x JOIN v_timeline_scope s ON s.timeline_id = x.timeline_id"
                          " AND x.game_time <= s.cutoff_gt WHERE x.commit_id = ? ORDER BY x.game_time DESC,"
                          " x.change_id DESC LIMIT 1", (c["commit_id"],)).fetchone()
        if last and last[0] in ("done", "withdrawn", "rejected"):
            continue
        sender = c["npc_id"]
        talked = M.last_talk(db, sender, player)
        quiet_since = max(c["created_gt"], talked or 0.0)
        due = quiet_since + COMMITMENT_QUIET_DAYS
        if not M.may_write(db, sender) or not since < due <= until:
            continue
        prof = M.profile(db, sender)
        cats = ("military_dispatch", "personal") if prof.authority == "commander" else ("personal",)
        out.append(Occasion(sender, "commitment", f"com:{c['commit_id']}:{int(quiet_since * 4)}", cats,
                            c["mission"], f"You agreed with {M.name_of(db, player)} on {c['mission']} ({c['objective']}),"
                            f" and you have heard nothing since. You want to know where it stands.", due,
                            topic_key=f"commitment:{c['commit_id']}", weight=0.15,
                            facts={"commit_id": c["commit_id"]}))
    return out


def absences(db, player: int, since: float, until: float) -> list[Occasion]:
    """A close friend has not seen the player for three weeks: an old acquaintance simply wants to speak."""
    out = []
    for r in db.execute("SELECT from_id, affinity, familiarity FROM v_relationship WHERE to_id = ? AND affinity >= 0.35"
                        " AND familiarity >= 0.35 ORDER BY from_id", (player,)).fetchall():
        sender = r[0]
        if not M.may_write(db, sender):
            continue
        talked = M.last_talk(db, sender, player)
        if talked is None:
            continue
        due = talked + ABSENCE_DAYS
        if not since < due <= until:
            continue
        recent = db.execute("SELECT 1 FROM v_courier_message WHERE sender_id = ? AND recipient_id = ? AND created_gt > ?",
                            (sender, player, until - ABSENCE_REPEAT_DAYS)).fetchone()
        if recent:
            continue
        out.append(Occasion(sender, "absence", f"abs:{sender}:{int(talked * 4)}", ("personal",),
                            "it has been a long while",
                            f"You have not seen {M.name_of(db, player)} in three weeks. Nothing is wrong; you simply "
                            f"miss their company and want to talk.", due, topic_key="personal", weight=0.0))
    return out


def court_warnings(db, player: int, since: float, until: float) -> list[Occasion]:
    """The Jarl's court warned the clerk (governance): the Jarl summons the player."""
    rows = db.execute("SELECT * FROM v_visible_event WHERE type = 'gov.warning' AND game_time > ? AND game_time <= ?",
                      (since, until)).fetchall()
    if not rows:
        return []
    jarl = M.figure_npc(db, "balgruuf")
    if jarl is None or not M.may_write(db, jarl):
        return []
    return [Occasion(jarl, "court_warning", f"gov:{ev['event_id']}", ("royal_summons",),
                     "the court's business", f"Your steward warned {M.name_of(db, player)} that the court's business is "
                     f"going badly. You want to hear it from them, in person, before you decide anything.",
                     ev["game_time"], urgency=3, topic_key="court:whiterun", weight=0.1, event_id=ev["event_id"],
                     meeting_place="Dragonsreach") for ev in rows]


SOURCES = (political_moves, advice_overtaken, territory_moves, invitations, reports, commitments, absences,
           court_warnings)


def find(db, player: int, since: float, until: float) -> list[Occasion]:
    out: list[Occasion] = []
    for src in SOURCES:
        out.extend(src(db, player, since, until))
    return sorted(out, key=lambda o: (o.gt, o.sender_id, o.key))
