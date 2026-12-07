-- 041: The First Ten, the Whiterun Company (livingworld/company/, Phase B, design doc 2026-12-07).
--
-- The company is a Plains Wardens detachment (035 detachment, key 'whiterun') whose roster is the territory garrison
-- roster (031) under site 'det:whiterun'. New here: each soldier's profile (origin, ring, archetype), the armour
-- commission with Adrianne Avenicci, training and ceremony results, and the unit measures. Cohesion is not stored:
-- it is read from the relationship view across Legion-Stormcloak pairs (company/measures.py).
--
-- Every row is on the save timeline and every state is an append-only row read through a view, as in 035, so an
-- older save shows the company as it was then.

-- A soldier's profile. origin: legion | stormcloak; ring: silver (legion) | gold (stormcloak). The latest row per
-- soldier holds; a later row records a changed assignment.
CREATE TABLE company_soldier (
  soldier_id   INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  company      TEXT NOT NULL DEFAULT 'whiterun',
  key          TEXT NOT NULL,                  -- 'marius' (company/data/company.json)
  origin       TEXT NOT NULL CHECK (origin IN ('legion','stormcloak')),
  ring         TEXT NOT NULL CHECK (ring IN ('silver','gold')),
  archetype    TEXT NOT NULL DEFAULT '',
  assignment   TEXT NOT NULL DEFAULT 'recruit',
  game_time    REAL NOT NULL,
  CHECK ((origin = 'legion' AND ring = 'silver') OR (origin = 'stormcloak' AND ring = 'gold'))
) STRICT;
CREATE INDEX company_soldier_npc ON company_soldier(npc_id, game_time);

CREATE VIEW v_company_soldier_row AS
SELECT c.* FROM company_soldier c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_company_soldier AS
SELECT c.* FROM v_company_soldier_row c
WHERE c.soldier_id = (SELECT c2.soldier_id FROM v_company_soldier_row c2 WHERE c2.npc_id = c.npc_id
                      ORDER BY c2.game_time DESC, c2.soldier_id DESC LIMIT 1);

-- The armour commission: one row per step. status: quoted, haggled (a haggle, ok in detail), declined, accepted
-- (deposit paid), ready (the smith finished), inspected, delivered (balance paid, crate to the armoury).
-- price = the agreed price in gold for the whole order; paid = gold paid at this step.
CREATE TABLE company_commission (
  step_id      INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  company      TEXT NOT NULL DEFAULT 'whiterun',
  status       TEXT NOT NULL CHECK (status IN ('quoted','haggled','declined','accepted','ready','inspected','delivered')),
  smith_id     INTEGER REFERENCES npc(npc_id),
  price        INTEGER NOT NULL DEFAULT 0 CHECK (price >= 0),
  paid         INTEGER NOT NULL DEFAULT 0 CHECK (paid >= 0),
  due_gt       REAL,
  detail_json  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail_json)),
  event_id     INTEGER REFERENCES world_event(event_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX company_commission_gt ON company_commission(company, game_time);

CREATE VIEW v_company_commission AS
SELECT c.* FROM company_commission c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

-- A measured result: a bout, a drill, a patrol, a presentation. score 0..1 where it has one.
CREATE TABLE company_result (
  result_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  company      TEXT NOT NULL DEFAULT 'whiterun',
  kind         TEXT NOT NULL,                  -- 'bout', 'armour', 'ring', 'address', later 'drill:<key>', 'patrol:<key>'
  npc_id       INTEGER REFERENCES npc(npc_id), -- whose result (the player for the player's bout)
  other_id     INTEGER REFERENCES npc(npc_id), -- the opponent or the instructor
  score        REAL CHECK (score IS NULL OR (score >= 0 AND score <= 1)),
  detail_json  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail_json)),
  event_id     INTEGER REFERENCES world_event(event_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX company_result_kind ON company_result(company, kind, game_time);
CREATE INDEX company_result_npc ON company_result(npc_id, game_time);

CREATE VIEW v_company_result AS
SELECT r.* FROM company_result r JOIN v_timeline_scope s ON s.timeline_id = r.timeline_id AND r.game_time <= s.cutoff_gt;

-- A change to a measure. scope 'unit' (npc_id NULL) or 'soldier'. The value is the start value plus every delta,
-- clamped to 0..1 (company/measures.py); nothing is ever set directly.
CREATE TABLE company_measure (
  measure_id   INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  company      TEXT NOT NULL DEFAULT 'whiterun',
  scope        TEXT NOT NULL CHECK (scope IN ('unit','soldier')),
  npc_id       INTEGER REFERENCES npc(npc_id),
  key          TEXT NOT NULL CHECK (key IN ('readiness','discipline','morale','civilian_trust','training')),
  delta        REAL NOT NULL,
  reason       TEXT NOT NULL DEFAULT '',
  event_id     INTEGER REFERENCES world_event(event_id),
  game_time    REAL NOT NULL,
  CHECK ((scope = 'unit') = (npc_id IS NULL))
) STRICT;
CREATE INDEX company_measure_key ON company_measure(company, scope, key, npc_id);

CREATE VIEW v_company_measure AS
SELECT m.* FROM company_measure m JOIN v_timeline_scope s ON s.timeline_id = m.timeline_id AND m.game_time <= s.cutoff_gt;

CREATE TRIGGER company_soldier_no_update BEFORE UPDATE ON company_soldier BEGIN SELECT RAISE(ABORT,'company_soldier is append-only'); END;
CREATE TRIGGER company_commission_no_update BEFORE UPDATE ON company_commission BEGIN SELECT RAISE(ABORT,'company_commission is append-only'); END;
CREATE TRIGGER company_result_no_update BEFORE UPDATE ON company_result BEGIN SELECT RAISE(ABORT,'company_result is append-only'); END;
CREATE TRIGGER company_measure_no_update BEFORE UPDATE ON company_measure BEGIN SELECT RAISE(ABORT,'company_measure is append-only'); END;

INSERT INTO schema_version(version, note) VALUES (41, 'The First Ten: Whiterun Company soldiers, commission, results, measures');
