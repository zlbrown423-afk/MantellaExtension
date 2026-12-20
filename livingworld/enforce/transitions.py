"""The Resisting faction transition table (E4 design), as DATA, and a Python MODEL of it.

THIS IS A MODEL, NOT PROOF (amendment 7). It checks that the design is consistent with itself: that the eight
transitions keep the six invariants under every order of events the tests try, including a save reload at each step.
It says nothing about what Papyrus or Skyrim VR will actually do. Every engine behaviour the design relies on is an
open in-game question (Q1-Q15 in the design doc), in particular:

* Q1  that faction enmity stops vanilla assault and murder detection for the enforcer's blows (UNVERIFIED);
* Q3  that removing the faction plus StopCombat makes the next blow an assault again (UNVERIFIED);
* Q8  that faction memberships and quest-script arrays are restored together on load (UNVERIFIED);
* Q12 that an essential NPC does not come out of bleedout hostile after StopCombat (UNVERIFIED).

Nothing in E1 adds anyone to any faction in the game. The plugin, its factions and this table in Papyrus are E4.

Flight follows one rule (amendment 1): an original offence of S1 allows no force, so a fleeing S1 suspect is never
put in Resisting and the outcome is an escape warrant; S2 and above allow pursuit with non-lethal force (rank 1).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from livingworld.enforce import config as C

ENGINE_STATUS = "unverified"     # every row's game column is an assumption until the in-game questions are answered

TABLE = (
    {"n": 1, "event": "demand", "server": "pre-check authority and grounds; open the encounter; an unlawful demand is recorded and stops here",
     "game": ["registry.write", "wanted.add", "timer.start"], "after": "wanted"},
    {"n": 2, "event": "refuse", "server": "record the refusal and the warning count",
     "game": ["nothing hostile", "after the final warning: offer the escort"], "after": "wanted"},
    {"n": 3, "event": "flee", "server": "demand given? original offence S1: no force, let them go; S2 and above: allow pursuit",
     "game": ["registry.raise", "resisting.add rank 1", "confidence 0", "player -> enforcer"], "after": "resisting 1 (S2+) / wanted (S1)"},
    {"n": 4, "event": "attack", "server": "record who struck first; add the suspect's own charge",
     "game": ["registry.raise", "resisting.add rank 2 or 3", "suspect StartCombat on the enforcer"], "after": "resisting 2 or 3"},
    {"n": 5, "event": "surrender", "server": "resistance R0; close the force allowance; start custody",
     "game": ["resisting.remove (first)", "StopCombat suspect", "StopCombat enforcer side", "restore confidence",
              "player leaves enforcer if no other encounter", "escort"], "after": "wanted"},
    {"n": 6, "event": "incapacitated", "server": "as 5; a death goes to review with the killing blow's force level",
     "game": ["as 5 on bleedout or paralysis", "on death: clear the slot"], "after": "none"},
    {"n": 7, "event": "escape", "server": "outcome escaped; escape warrant with evading_arrest",
     "game": ["as 5 without custody", "keep wanted until the warrant is served"], "after": "wanted"},
    {"n": 8, "event": "reload", "server": "report which encounters are still active on the loaded timeline",
     "game": ["clear slots past their time limit", "send the registry", "clear every slot the server does not confirm"],
     "after": "whatever the server confirms, else none"},
)


@dataclass
class Slot:
    encounter_id: int
    actor: str
    rank: int = 0                 # 0 = Wanted only, 1..3 Resisting rank
    last_step_gt: float = 0.0
    confidence_saved: bool = False


@dataclass
class RegistryModel:
    """The E4 registry as a model: four slots, Wanted / Resisting membership, the player's Enforcer membership,
    combat pairs, and an operation log in order."""
    slots: dict[str, Slot] = field(default_factory=dict)
    wanted: set[str] = field(default_factory=set)
    resisting: dict[str, int] = field(default_factory=dict)
    enforcer: set[str] = field(default_factory=set)
    combat: set[tuple[str, str]] = field(default_factory=set)
    log: list[str] = field(default_factory=list)
    reconciled: bool = True
    followers: set[str] = field(default_factory=set)
    player: str = "player"

    def _op(self, s: str) -> None:
        self.log.append(s)

    def _remove_resisting(self, actor: str) -> None:
        if actor in self.resisting:
            del self.resisting[actor]
            self._op(f"resisting.remove {actor}")
        else:
            self._op(f"resisting.remove {actor} (not a member)")

    def _player_leaves_enforcer_if_idle(self) -> None:
        if self.player in self.enforcer and not self.resisting:
            self.enforcer.discard(self.player)
            self._op("enforcer.remove player")

    def demand(self, encounter_id: int, actor: str, gt: float, *, lawful: bool) -> bool:
        self._need_reconciled()
        if not lawful:
            self._op(f"demand {encounter_id} unlawful: nothing in game")
            return False
        if actor not in self.slots and len(self.slots) >= C.rules()["resisting"]["slots"]:
            self._op(f"registry full: {actor} not registered")
            return False
        self.slots[actor] = Slot(encounter_id, actor, 0, gt)
        self._op(f"registry.write {actor}")
        self.wanted.add(actor)
        self._op(f"wanted.add {actor}")
        return True

    def refuse(self, actor: str, gt: float) -> None:
        self._need_reconciled()
        if actor in self.slots:
            self.slots[actor].last_step_gt = gt
        self._op(f"refuse {actor}: nothing hostile")

    def flee(self, actor: str, gt: float, *, basis_severity: str, observed_by_game: bool, lawful: bool) -> None:
        self._need_reconciled()
        if not (lawful and observed_by_game and actor in self.slots):
            self._op(f"flee {actor}: no Resisting (not lawful, not seen by the game, or not registered)")
            return
        from livingworld.enforce import force as F
        if F.allowed("R3", basis_severity) == "F0":
            self.slots[actor].last_step_gt = gt
            self._op(f"flee {actor}: original offence {basis_severity} allows no force; no Resisting")
            return
        self._add_resisting(actor, 1, gt)
        self.slots[actor].confidence_saved = True
        self._op(f"confidence 0 {actor}")
        self._player_joins_enforcer()

    def attack(self, actor: str, gt: float, *, deadly: bool, observed_by_game: bool, lawful: bool) -> None:
        self._need_reconciled()
        if not (lawful and observed_by_game and actor in self.slots):
            self._op(f"attack {actor}: no Resisting (vanilla assault rules apply in full)")
            return
        self._add_resisting(actor, 3 if deadly else 2, gt)
        self.combat.add((actor, "enforcer"))
        self._op(f"StartCombat {actor} -> enforcer")
        self._player_joins_enforcer()

    def _add_resisting(self, actor: str, rank: int, gt: float) -> None:
        if actor == self.player:
            raise AssertionError("the player is never put in Resisting")
        slot = self.slots[actor]
        slot.rank = max(slot.rank, rank)
        slot.last_step_gt = gt
        self._op(f"registry.raise {actor} {slot.rank}")
        self.resisting[actor] = slot.rank
        self._op(f"resisting.add {actor} {slot.rank}")

    def _player_joins_enforcer(self) -> None:
        if self.player not in self.enforcer:
            self.enforcer.add(self.player)
            self._op("enforcer.add player")

    def _stand_down(self, actor: str, *, custody: bool, keep_wanted: bool, dead: bool = False) -> None:
        self._remove_resisting(actor)                      # always the first operation
        self.combat = {(a, b) for (a, b) in self.combat if a != actor and b != actor}
        self._op(f"StopCombat {actor}")
        self._op(f"StopCombat enforcer side on {actor}")
        slot = self.slots.get(actor)
        if slot is not None and slot.confidence_saved:
            slot.confidence_saved = False
            self._op(f"confidence restore {actor}")
        self._player_leaves_enforcer_if_idle()
        if custody:
            self._op(f"escort {actor}")
        if dead or not keep_wanted:
            self.slots.pop(actor, None)
            self._op(f"registry.clear {actor}")
            if dead:
                self.wanted.discard(actor)
                self._op(f"wanted.remove {actor}")
        elif slot is not None:
            slot.rank = 0

    def surrender(self, actor: str, gt: float) -> None:
        self._stand_down(actor, custody=True, keep_wanted=True)

    def incapacitated(self, actor: str, gt: float, *, dead: bool = False) -> None:
        self._stand_down(actor, custody=not dead, keep_wanted=not dead, dead=dead)

    def escape(self, actor: str, gt: float) -> None:
        self._stand_down(actor, custody=False, keep_wanted=True)

    def tick(self, gt: float) -> None:
        """Time limit: no membership outlives ttl_days after its last encounter step."""
        ttl = C.rules()["resisting"]["ttl_days"]
        for actor, slot in list(self.slots.items()):
            if actor in self.resisting and gt - slot.last_step_gt > ttl:
                self._op(f"ttl expired {actor}")
                self._stand_down(actor, custody=False, keep_wanted=True)

    def save(self) -> dict:
        import copy
        return copy.deepcopy({"slots": self.slots, "wanted": self.wanted, "resisting": self.resisting,
                              "enforcer": self.enforcer, "combat": self.combat})

    def load(self, saved: dict) -> None:
        """A save load: memberships come back as saved, and nothing may use them until reconcile() runs."""
        import copy
        for k, v in copy.deepcopy(saved).items():
            setattr(self, k, v)
        self.reconciled = False
        self._op("load")

    def reconcile(self, confirmed_encounters: set[int], gt: float) -> None:
        ttl = C.rules()["resisting"]["ttl_days"]
        for actor, slot in list(self.slots.items()):
            if gt - slot.last_step_gt > ttl and actor in self.resisting:
                self._op(f"reconcile: {actor} past its time limit")
                self._stand_down(actor, custody=False, keep_wanted=slot.encounter_id in confirmed_encounters)
            elif slot.encounter_id not in confirmed_encounters:
                self._op(f"reconcile: {actor} not confirmed by the server")
                self._stand_down(actor, custody=False, keep_wanted=False)
                self.wanted.discard(actor)
        for actor in list(self.resisting):
            if actor not in self.slots:                  # orphan: in the faction but not the registry
                self._op(f"reconcile: orphan {actor}")
                self._remove_resisting(actor)
        self._player_leaves_enforcer_if_idle()
        self.reconciled = True

    def _need_reconciled(self) -> None:
        if not self.reconciled:
            raise AssertionError("the registry was used after a load before it was reconciled")

    def violations(self, gt: float, live_encounters: set[int] | None = None) -> list[str]:
        """The six invariants, as checkable statements about the model's state."""
        out = []
        ttl = C.rules()["resisting"]["ttl_days"]
        for actor in self.resisting:
            if actor not in self.slots:
                out.append(f"I1: {actor} is in Resisting without a registry slot")
            elif gt - self.slots[actor].last_step_gt > ttl + 1e-12:
                out.append(f"I4: {actor} is in Resisting past its time limit")
            if live_encounters is not None and actor in self.slots and self.slots[actor].encounter_id not in live_encounters:
                out.append(f"I6/I5: {actor} is hostile with no live lawful encounter")
        if self.player in self.resisting:
            out.append("I2: the player is in Resisting")
        for f in self.followers:
            if f in self.enforcer:
                out.append(f"I2: follower {f} is in Enforcer")
        if self.player in self.enforcer and not self.resisting:
            out.append("the player is left in Enforcer with nobody resisting")
        return out
