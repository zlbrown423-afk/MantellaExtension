"""The legal code: offenses, the codes of law, hold edicts and what was enacted, amended or repealed in play.

``data/offenses.json`` defines every offense once: its elements (each with the one facet the evidence layer
evaluates: event, identity, intent or responsibility), severity, defenses and penalty ranges. A *code* says which
offenses apply: the Lex Imperii in Imperial holds, the Stormcloak code (the same, without the Concordat's Talos ban)
in Stormcloak holds. A hold's *edicts* add or remove offenses and override penalties. ``law_change`` rows (migration
034) are what Jarls change in play: they apply only to deeds from their ``effective_gt`` on, so no law applies
backwards.

``in_force(db, hold, gt)`` resolves all of it for one hold on one day. Its ``version`` is a short hash of the
resolved law, which a case stores so a later amendment never changes how an old deed is judged.
"""
from __future__ import annotations

import copy
import functools
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DATA = Path(__file__).parent / "data"
FACETS = ("event", "identity", "intent", "responsibility")
SEVERITIES = ("S1", "S2", "S3", "S4", "S5")
FORUMS = ("magistrate", "hold_court", "military_tribunal")
ALLEGIANCES = ("imperial", "stormcloak")
CHANGE_KINDS = ("enact", "amend", "repeal", "allegiance")
AMENDABLE = ("name", "severity", "penalties", "defenses", "public", "note", "elements_text", "escalate")


def _load(rel: str) -> dict:
    with open(DATA / rel, encoding="utf-8") as f:
        return json.load(f)


@dataclass(frozen=True)
class Element:
    key: str
    facet: str
    text: str
    aggravating_only: bool = False


@dataclass(frozen=True)
class Offense:
    key: str
    name: str
    category: str
    severity: str
    elements: tuple[Element, ...]
    defenses: tuple[str, ...]
    penalties: dict
    public: str
    lesser_included: tuple[str, ...] = ()
    requires_office: bool = False
    military: bool = False
    edict_only: bool = False
    needs_findings: int = 0
    severity_from_target: bool = False
    escalate: dict | None = None
    note: str = ""

    @property
    def forum(self) -> str:
        if self.military:
            return "military_tribunal"
        return severity_info(self.severity)["forum"]

    @property
    def required(self) -> tuple[Element, ...]:
        """The elements a conviction needs (an aggravating-only element is not one of them)."""
        return tuple(e for e in self.elements if not e.aggravating_only)

    def element(self, key: str) -> Element | None:
        return next((e for e in self.elements if e.key == key), None)

    def as_dict(self) -> dict:
        d = {"key": self.key, "name": self.name, "category": self.category, "severity": self.severity,
             "elements": [{"key": e.key, "facet": e.facet, "text": e.text,
                           **({"aggravating_only": True} if e.aggravating_only else {})} for e in self.elements],
             "defenses": list(self.defenses), "penalties": self.penalties, "public": self.public}
        for k in ("lesser_included",):
            if getattr(self, k):
                d[k] = list(getattr(self, k))
        for k in ("requires_office", "military", "edict_only", "severity_from_target"):
            if getattr(self, k):
                d[k] = True
        if self.needs_findings:
            d["needs_findings"] = self.needs_findings
        if self.escalate:
            d["escalate"] = self.escalate
        if self.note:
            d["note"] = self.note
        return d


def offense_from(d: dict) -> Offense:
    return Offense(
        d["key"], d["name"], d.get("category", ""), d["severity"],
        tuple(Element(e["key"], e["facet"], e["text"], bool(e.get("aggravating_only"))) for e in d["elements"]),
        tuple(d.get("defenses") or ()), dict(d.get("penalties") or {}), d.get("public", ""),
        tuple(d.get("lesser_included") or ()), bool(d.get("requires_office")), bool(d.get("military")),
        bool(d.get("edict_only")), int(d.get("needs_findings") or 0), bool(d.get("severity_from_target")),
        d.get("escalate"), d.get("note", ""))


@functools.lru_cache(maxsize=1)
def _offenses_raw() -> dict:
    return _load("offenses.json")


@functools.lru_cache(maxsize=1)
def offenses() -> dict[str, Offense]:
    """Every offense defined, whatever code applies it."""
    return {d["key"]: offense_from(d) for d in _offenses_raw()["offenses"]}


def offense(key: str) -> Offense | None:
    return offenses().get(key)


def severity_info(sev: str) -> dict:
    return dict(_offenses_raw()["severity"][sev])


def categories() -> dict[str, str]:
    return dict(_offenses_raw()["categories"])


@dataclass(frozen=True)
class Code:
    key: str
    name: str
    allegiance: str
    base: str | None
    include: Any
    exclude: tuple[str, ...]
    overrides: dict


@functools.lru_cache(maxsize=1)
def codes() -> dict[str, Code]:
    out = {}
    for p in sorted((DATA / "codes").glob("*.json")):
        if p.name.startswith("hold_"):
            continue
        d = _load(f"codes/{p.name}")
        out[d["key"]] = Code(d["key"], d["name"], d["allegiance"], d.get("base"), d.get("include", "all"),
                             tuple(d.get("exclude") or ()), dict(d.get("overrides") or {}))
    return out


def code_for(allegiance: str) -> Code:
    return next(c for c in codes().values() if c.allegiance == allegiance)


@dataclass(frozen=True)
class Edicts:
    hold: str
    add: tuple[str, ...]
    remove: tuple[str, ...]
    overrides: dict


@functools.lru_cache(maxsize=1)
def edicts() -> dict[str, Edicts]:
    out = {}
    for p in sorted((DATA / "codes").glob("hold_*.json")):
        d = _load(f"codes/{p.name}")
        out[d["hold"]] = Edicts(d["hold"], tuple(d.get("add") or ()), tuple(d.get("remove") or ()),
                                dict(d.get("overrides") or {}))
    return out


# ---- holds ----

def holds() -> dict[str, dict]:
    """Hold name -> {'places': [...], 'side': 'imperial'|'stormcloak'} (shared with the guard's uniform data)."""
    from livingworld.guard import uniform
    return dict(uniform._data()["holds"])


def hold_of(location: str | None) -> str | None:
    from livingworld.guard import uniform
    return uniform.hold_of(location)


def _norm_hold(hold: str) -> str:
    for h in holds():
        if h.lower() == (hold or "").strip().lower():
            return h
    raise ValueError(f"unknown hold {hold!r}")


def allegiance(db, hold: str, gt: float) -> str:
    """Which side the hold's Jarl stands with on that day: a change made in play, else the game's starting side."""
    hold = _norm_hold(hold)
    if db is not None:
        r = db.execute("SELECT body_json FROM v_law_change WHERE hold = ? AND kind = 'allegiance' AND effective_gt <= ?"
                       " ORDER BY effective_gt DESC, change_id DESC LIMIT 1", (hold, gt)).fetchone()
        if r is not None:
            side = json.loads(r[0]).get("allegiance")
            if side in ALLEGIANCES:
                return side
    side = holds()[hold].get("side")
    return side if side in ALLEGIANCES else "imperial"


# ---- resolving the law in force ----

def _apply_override(d: dict, ov: dict) -> dict:
    d = copy.deepcopy(d)
    for k, v in ov.items():
        if k not in AMENDABLE:
            raise ValueError(f"cannot override {k!r} of an offense")
        if k == "penalties":
            d["penalties"] = {**d.get("penalties", {}), **v}
        elif k == "elements_text":
            for e in d["elements"]:
                if e["key"] in v:
                    e["text"] = v[e["key"]]
        else:
            d[k] = v
    return d


def _code_offenses(code: Code) -> dict[str, dict]:
    if code.base:
        out = _code_offenses(codes()[code.base])
    else:
        out = {k: o.as_dict() for k, o in offenses().items() if not o.edict_only}
        if code.include != "all":
            out = {k: v for k, v in out.items() if k in set(code.include)}
    for k in code.exclude:
        out.pop(k, None)
    for k, ov in code.overrides.items():
        if k in out:
            out[k] = _apply_override(out[k], ov)
    return out


@dataclass(frozen=True)
class LawInForce:
    hold: str
    gt: float
    allegiance: str
    code: Code
    offenses: dict[str, Offense]
    changes: tuple[int, ...]       # law_change ids that shaped it
    version: str

    def get(self, key: str) -> Offense | None:
        return self.offenses.get(key)

    def applies(self, key: str) -> bool:
        return key in self.offenses


def in_force(db, hold: str, gt: float) -> LawInForce:
    """The law of ``hold`` for a deed done at game time ``gt``."""
    hold = _norm_hold(hold)
    side = allegiance(db, hold, gt)
    code = code_for(side)
    law = _code_offenses(code)
    ed = edicts().get(hold)
    if ed is not None:
        for k in ed.add:
            if k in offenses():
                law[k] = offenses()[k].as_dict()
        for k in ed.remove:
            law.pop(k, None)
        for k, ov in ed.overrides.items():
            if k in law:
                law[k] = _apply_override(law[k], ov)
    used: list[int] = []
    if db is not None:
        rows = db.execute("SELECT change_id, kind, offense_key, body_json FROM v_law_change WHERE hold = ? AND"
                          " kind <> 'allegiance' AND effective_gt <= ? ORDER BY effective_gt, change_id",
                          (hold, gt)).fetchall()
        for change_id, kind, key, body in rows:
            body = json.loads(body)
            if kind == "repeal":
                if law.pop(key, None) is not None:
                    used.append(change_id)
            elif kind == "enact":
                base = body.get("offense") or (offenses()[key].as_dict() if key in offenses() else None)
                if base is not None:
                    law[key] = _apply_override(dict(base, key=key), body.get("overrides") or {})
                    used.append(change_id)
            elif kind == "amend" and key in law:
                law[key] = _apply_override(law[key], body.get("overrides") or {})
                used.append(change_id)
    resolved = {k: offense_from(v) for k, v in sorted(law.items())}
    digest = hashlib.sha1(json.dumps({"code": code.key, "law": law}, sort_keys=True).encode()).hexdigest()[:12]
    return LawInForce(hold, gt, side, code, resolved, tuple(used), f"{code.key}:{digest}")


# ---- changes made in play ----

def _timeline(db) -> int:
    return db.execute("SELECT timeline_id FROM timeline WHERE is_active = 1").fetchone()[0]


def _write(db, hold: str, kind: str, offense_key: str | None, body: dict, gt: float, effective_gt: float | None,
           enacted_by: int | None, reason: str) -> int:
    cur = db.execute("INSERT INTO law_change (timeline_id, hold, kind, offense_key, body_json, enacted_by, reason,"
                     " effective_gt, game_time) VALUES (?,?,?,?,?,?,?,?,?)",
                     (_timeline(db), _norm_hold(hold), kind, offense_key, json.dumps(body), enacted_by, reason,
                      gt if effective_gt is None else max(gt, effective_gt), gt))
    return cur.lastrowid


def enact(db, hold: str, key: str, gt: float, *, offense_def: dict | None = None, overrides: dict | None = None,
          effective_gt: float | None = None, enacted_by: int | None = None, reason: str = "") -> int:
    """A Jarl's edict: an offense from offenses.json (by key) or a new one (``offense_def``) applies in the hold."""
    if offense_def is not None:
        problems = validate_offense(dict(offense_def, key=key))
        if problems:
            raise ValueError("; ".join(problems))
    elif key not in offenses():
        raise ValueError(f"no offense {key!r}; give offense_def to enact a new one")
    for k in (overrides or {}):
        if k not in AMENDABLE:
            raise ValueError(f"cannot override {k!r} of an offense")
    body = {"overrides": overrides or {}}
    if offense_def is not None:
        body["offense"] = offense_def
    return _write(db, hold, "enact", key, body, gt, effective_gt, enacted_by, reason)


def amend(db, hold: str, key: str, overrides: dict, gt: float, *, effective_gt: float | None = None,
          enacted_by: int | None = None, reason: str = "") -> int:
    for k in overrides:
        if k not in AMENDABLE:
            raise ValueError(f"cannot amend {k!r} of an offense")
    if "severity" in overrides and overrides["severity"] not in SEVERITIES:
        raise ValueError(f"unknown severity {overrides['severity']!r}")
    return _write(db, hold, "amend", key, {"overrides": overrides}, gt, effective_gt, enacted_by, reason)


def repeal(db, hold: str, key: str, gt: float, *, effective_gt: float | None = None, enacted_by: int | None = None,
           reason: str = "") -> int:
    return _write(db, hold, "repeal", key, {}, gt, effective_gt, enacted_by, reason)


def set_allegiance(db, hold: str, side: str, gt: float, *, enacted_by: int | None = None, reason: str = "") -> int:
    """The hold changes sides (the civil war): from now on its code is that side's."""
    if side not in ALLEGIANCES:
        raise ValueError(f"unknown allegiance {side!r}")
    return _write(db, hold, "allegiance", None, {"allegiance": side}, gt, None, enacted_by, reason)


# ---- checking the data ----

def validate_offense(d: dict) -> list[str]:
    out = []
    key = d.get("key", "?")
    if d.get("severity") not in SEVERITIES:
        out.append(f"{key}: unknown severity {d.get('severity')!r}")
    els = d.get("elements") or []
    if not els:
        out.append(f"{key}: no elements")
    seen = set()
    for e in els:
        if e.get("facet") not in FACETS:
            out.append(f"{key}.{e.get('key')}: unknown facet {e.get('facet')!r}")
        if e.get("key") in seen:
            out.append(f"{key}: element {e.get('key')!r} twice")
        seen.add(e.get("key"))
        if not (e.get("text") or "").strip():
            out.append(f"{key}.{e.get('key')}: no text")
    if els and all(e.get("aggravating_only") for e in els):
        out.append(f"{key}: every element is aggravating-only")
    if els and not any(e.get("facet") == "identity" for e in els):
        out.append(f"{key}: no identity element (who did it)")
    for name, rng in (d.get("penalties") or {}).items():
        if isinstance(rng, list):
            lo, hi = rng
            if lo is None or lo < 0 or (hi is not None and hi < lo):
                out.append(f"{key}: penalty {name} range {rng} is out of order")
    if not (d.get("public") or "").strip():
        out.append(f"{key}: no plain-words description")
    return out


def validate() -> list[str]:
    """Every problem in the shipped law data (empty when it is sound)."""
    out = []
    raw = _offenses_raw()
    keys = [d["key"] for d in raw["offenses"]]
    if len(keys) != len(set(keys)):
        out.append("an offense key is used twice")
    for d in raw["offenses"]:
        out += validate_offense(d)
        if d.get("category") not in raw["categories"]:
            out.append(f"{d['key']}: unknown category {d.get('category')!r}")
        for k in d.get("lesser_included") or ():
            if k not in offenses():
                out.append(f"{d['key']}: lesser included offense {k!r} is not defined")
    for cat in raw["categories"]:
        if not any(d.get("category") == cat for d in raw["offenses"]):
            out.append(f"category {cat!r} has no offense")
    for code in codes().values():
        if code.base and code.base not in codes():
            out.append(f"code {code.key}: unknown base {code.base!r}")
        for k in tuple(code.exclude) + tuple(code.overrides):
            if k not in offenses():
                out.append(f"code {code.key}: unknown offense {k!r}")
    for side in ALLEGIANCES:
        if not any(c.allegiance == side for c in codes().values()):
            out.append(f"no code for allegiance {side!r}")
    for ed in edicts().values():
        if ed.hold not in holds():
            out.append(f"edicts for unknown hold {ed.hold!r}")
        for k in ed.add + ed.remove + tuple(ed.overrides):
            if k not in offenses():
                out.append(f"edicts of {ed.hold}: unknown offense {k!r}")
    return out
