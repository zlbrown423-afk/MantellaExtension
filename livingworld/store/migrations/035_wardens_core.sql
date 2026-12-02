-- 035: Plains Wardens detachments, core (livingworld/wardens/, design doc 2026-12-02, phases 1-2).
--
-- A detachment is a body of Plains Wardens with an area, posts and a commander (first: Riften, Grelka). Its roster
-- is NOT a new table: it is the territory garrison roster (031 garrison_assignment / garrison_status) with site key
-- 'det:<key>' and faction 'wardens', so one person has one live posting across camps and detachments alike.
--
-- New here: the detachment and its commander history, each Warden's availability, patrol shifts, the cover identity
-- of undercover Wardens and who knows the truth, and the commander's decisions with the authority they used.
--
-- Every row is on the save timeline and every state is an append-only row read through a view, so loading an older
-- save shows the detachment, its shifts and its secrets as they were then, and one branch never sees another's.

CREATE TABLE detachment (
  det_id       INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  key          TEXT NOT NULL,                  -- 'riften'
  name         TEXT NOT NULL,                  -- 'Riften Detachment'
  inst_key     TEXT NOT NULL DEFAULT 'plains_wardens',
  site_key     TEXT NOT NULL,                  -- 'det:riften' in garrison_assignment
  area         TEXT NOT NULL,                  -- 'Riften'
  hold         TEXT,
  founded_gt   REAL NOT NULL
) STRICT;
CREATE INDEX detachment_key ON detachment(key, founded_gt);

CREATE VIEW v_detachment_row AS
SELECT d.* FROM detachment d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.founded_gt <= s.cutoff_gt;

-- commander: a new commander (commander_id); status: active | suspended | disbanded; setting: one named setting.
CREATE TABLE detachment_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  det_id        INTEGER NOT NULL REFERENCES detachment(det_id),
  kind          TEXT NOT NULL CHECK (kind IN ('commander','status','setting')),
  commander_id  INTEGER REFERENCES npc(npc_id),
  status        TEXT CHECK (status IS NULL OR status IN ('active','suspended','disbanded')),
  setting_key   TEXT,
  value_json    TEXT NOT NULL DEFAULT 'null' CHECK (json_valid(value_json)),
  reason        TEXT NOT NULL DEFAULT '',
  set_by        TEXT NOT NULL CHECK (set_by IN ('player','rules','admin','game')),
  event_id      INTEGER REFERENCES world_event(event_id),
  game_time     REAL NOT NULL,
  CHECK (kind <> 'commander' OR commander_id IS NOT NULL),
  CHECK (kind <> 'status' OR status IS NOT NULL),
  CHECK (kind <> 'setting' OR setting_key IS NOT NULL)
) STRICT;
CREATE INDEX detachment_change_det ON detachment_change(det_id, kind, game_time);

CREATE VIEW v_detachment_change AS
SELECT c.* FROM detachment_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

-- The detachment as it stands: its latest commander and status (a detachment never given a status is active).
CREATE VIEW v_detachment AS
SELECT d.*,
  (SELECT c.commander_id FROM v_detachment_change c WHERE c.det_id = d.det_id AND c.kind = 'commander'
   ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS commander_id,
  COALESCE((SELECT c.status FROM v_detachment_change c WHERE c.det_id = d.det_id AND c.kind = 'status'
   ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1), 'active') AS status
FROM v_detachment_row d;

-- A Warden's availability. origin: game (the game reported it), rules (a commander's rule), simulated (the offscreen
-- tick decided it, nobody saw it happen), admin (a test command), player (the player's order).
CREATE TABLE personnel_state (
  state_id     INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  det_id       INTEGER NOT NULL REFERENCES detachment(det_id),
  state        TEXT NOT NULL CHECK (state IN ('available','off_duty','injured','missing','intel_duty','suspended','dead')),
  origin       TEXT NOT NULL CHECK (origin IN ('game','rules','simulated','admin','player')),
  note         TEXT NOT NULL DEFAULT '',
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX personnel_state_npc ON personnel_state(npc_id, game_time);

CREATE VIEW v_personnel_state_row AS
SELECT p.* FROM personnel_state p JOIN v_timeline_scope s ON s.timeline_id = p.timeline_id AND p.game_time <= s.cutoff_gt;

CREATE VIEW v_personnel_state AS
SELECT p.* FROM v_personnel_state_row p
WHERE p.state_id = (SELECT p2.state_id FROM v_personnel_state_row p2 WHERE p2.npc_id = p.npc_id
                    ORDER BY p2.game_time DESC, p2.state_id DESC LIMIT 1);

-- A patrol shift: which post a Warden keeps and between which hours (0-23, end may be lower than start for a night
-- shift). post_key NULL = taken off patrol. The latest row per Warden is the shift in force.
CREATE TABLE patrol_shift (
  shift_id     INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  det_id       INTEGER NOT NULL REFERENCES detachment(det_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  post_key     TEXT,
  start_hour   INTEGER NOT NULL CHECK (start_hour BETWEEN 0 AND 23),
  end_hour     INTEGER NOT NULL CHECK (end_hour BETWEEN 0 AND 23),
  set_by       TEXT NOT NULL CHECK (set_by IN ('rules','commander','player','admin')),
  decision_id  INTEGER,                         -- command_decision that made it, when there was one
  reason       TEXT NOT NULL DEFAULT '',
  game_time    REAL NOT NULL,
  CHECK (start_hour <> end_hour)
) STRICT;
CREATE INDEX patrol_shift_npc ON patrol_shift(npc_id, game_time);

CREATE VIEW v_patrol_shift_row AS
SELECT p.* FROM patrol_shift p JOIN v_timeline_scope s ON s.timeline_id = p.timeline_id AND p.game_time <= s.cutoff_gt;

CREATE VIEW v_patrol_shift AS
SELECT p.* FROM v_patrol_shift_row p
WHERE p.shift_id = (SELECT p2.shift_id FROM v_patrol_shift_row p2 WHERE p2.npc_id = p.npc_id
                    ORDER BY p2.game_time DESC, p2.shift_id DESC LIMIT 1);

-- An undercover Warden's two identities. status 'ended' closes the cover (recalled, exposed for good, or dead).
CREATE TABLE cover_identity (
  cover_id     INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  det_id       INTEGER NOT NULL REFERENCES detachment(det_id),
  public_org   TEXT NOT NULL,                  -- 'riften_guard'
  public_role  TEXT NOT NULL,                  -- 'a Riften city guard'
  true_org     TEXT NOT NULL DEFAULT 'plains_wardens',
  status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','ended')),
  note         TEXT NOT NULL DEFAULT '',
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX cover_identity_npc ON cover_identity(npc_id, game_time);

CREATE VIEW v_cover_identity_row AS
SELECT c.* FROM cover_identity c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_cover_identity AS
SELECT c.* FROM v_cover_identity_row c
WHERE c.status = 'active'
  AND c.cover_id = (SELECT c2.cover_id FROM v_cover_identity_row c2 WHERE c2.npc_id = c.npc_id
                    ORDER BY c2.game_time DESC, c2.cover_id DESC LIMIT 1);

-- Who knows an undercover Warden's true allegiance, and how. assigned = a fellow Warden of the detachment;
-- commander = their commander; player = the player (who commands them); told = a named person said so;
-- deduced = worked it out (a recorded reason in note); witnessed = saw something that gave it away;
-- exposed = the cover was blown in front of them.
CREATE TABLE cover_knowledge (
  know_id      INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  holder_id    INTEGER NOT NULL REFERENCES npc(npc_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  origin       TEXT NOT NULL CHECK (origin IN ('assigned','commander','player','told','deduced','witnessed','exposed')),
  told_by_id   INTEGER REFERENCES npc(npc_id),
  note         TEXT NOT NULL DEFAULT '',
  game_time    REAL NOT NULL,
  CHECK (holder_id <> npc_id),
  CHECK (origin <> 'told' OR told_by_id IS NOT NULL),
  CHECK (told_by_id IS NULL OR told_by_id <> holder_id)
) STRICT;
CREATE UNIQUE INDEX cover_knowledge_once ON cover_knowledge(timeline_id, holder_id, npc_id);
CREATE INDEX cover_knowledge_npc ON cover_knowledge(npc_id);

CREATE VIEW v_cover_knowledge AS
SELECT k.* FROM cover_knowledge k JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id AND k.game_time <= s.cutoff_gt;

-- A commander's decision and the authority it rested on. authority: independent | conditional | player (needs the
-- player's say). outcome: done, declined (the commander refused, reason given), clarify (asked what was meant),
-- proposed (a recommendation), pending_player (waits for the player), approved / denied (the player answered).
-- decided_by: rules (deterministic), player, model_advised (a model suggested it and the rules accepted it), admin.
CREATE TABLE command_decision (
  decision_id   INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  det_id        INTEGER NOT NULL REFERENCES detachment(det_id),
  commander_id  INTEGER REFERENCES npc(npc_id),
  kind          TEXT NOT NULL,                 -- a key of wardens/data/authority.json
  authority     TEXT NOT NULL CHECK (authority IN ('independent','conditional','player')),
  outcome       TEXT NOT NULL CHECK (outcome IN ('done','declined','clarify','proposed','pending_player','approved','denied')),
  reason        TEXT NOT NULL DEFAULT '',
  decided_by    TEXT NOT NULL CHECK (decided_by IN ('rules','player','model_advised','admin')),
  answers_id    INTEGER REFERENCES command_decision(decision_id),   -- the pending decision a player answer settles
  detail_json   TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail_json)),
  game_time     REAL NOT NULL
) STRICT;
CREATE INDEX command_decision_det ON command_decision(det_id, game_time);

CREATE VIEW v_command_decision AS
SELECT d.* FROM command_decision d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.game_time <= s.cutoff_gt;

CREATE TRIGGER detachment_no_update BEFORE UPDATE ON detachment BEGIN SELECT RAISE(ABORT,'detachment is append-only'); END;
CREATE TRIGGER detachment_change_no_update BEFORE UPDATE ON detachment_change BEGIN SELECT RAISE(ABORT,'detachment_change is append-only'); END;
CREATE TRIGGER personnel_state_no_update BEFORE UPDATE ON personnel_state BEGIN SELECT RAISE(ABORT,'personnel_state is append-only'); END;
CREATE TRIGGER patrol_shift_no_update BEFORE UPDATE ON patrol_shift BEGIN SELECT RAISE(ABORT,'patrol_shift is append-only'); END;
CREATE TRIGGER cover_identity_no_update BEFORE UPDATE ON cover_identity BEGIN SELECT RAISE(ABORT,'cover_identity is append-only'); END;
CREATE TRIGGER cover_knowledge_no_update BEFORE UPDATE ON cover_knowledge BEGIN SELECT RAISE(ABORT,'cover_knowledge is append-only'); END;
CREATE TRIGGER command_decision_no_update BEFORE UPDATE ON command_decision BEGIN SELECT RAISE(ABORT,'command_decision is append-only'); END;

INSERT INTO schema_version(version, note) VALUES (35, 'wardens core: detachments, shifts, cover identities, command decisions');
