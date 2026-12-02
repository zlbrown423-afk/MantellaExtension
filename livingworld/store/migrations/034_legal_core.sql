-- 034: legal code and offices, phase J1 of the legal system (livingworld/law/; design doc 2026-12-01).
--
-- The law itself is data (law/data/offenses.json + codes/*.json). What changes in play is written here:
--
--   law_change   a Jarl's edict (enact), an amendment, a repeal, or a hold changing allegiance (which picks the
--                Imperial or the Stormcloak code). A case later cites the law as it stood on the offense's date,
--                so nothing here applies backwards.
--   office_term  who holds a judicial or executive office in a hold (Jarl, steward, magistrate, judge, captain,
--                reeve). Defaults come from law/data/offices.json; a row here is an appointment made in play, or
--                a default made concrete the first time its holder is suspended or removed.
--   office_term_change  suspension, removal, resignation, replacement, restoration of a term.
--
-- All on the save timeline: loading an older save hides later edicts and appointments, like everything else.
-- The evidence layer's tables are 033; the case tables (J2) come in a later migration.

CREATE TABLE law_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,                  -- 'The Rift', 'Whiterun' (guard/data/uniforms.json hold names)
  kind          TEXT NOT NULL CHECK (kind IN ('enact','amend','repeal','allegiance')),
  offense_key   TEXT,                           -- NULL only for 'allegiance'
  body_json     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(body_json)),
  enacted_by    INTEGER REFERENCES npc(npc_id), -- the Jarl, usually; NULL when off-screen
  reason        TEXT NOT NULL DEFAULT '',
  effective_gt  REAL NOT NULL,                  -- the law applies to deeds on or after this game time
  game_time     REAL NOT NULL,                  -- when it was written
  CHECK ((kind = 'allegiance') = (offense_key IS NULL))
) STRICT;
CREATE INDEX law_change_hold ON law_change(hold, effective_gt);

CREATE VIEW v_law_change AS
SELECT c.* FROM law_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE TABLE office_term (
  term_id       INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,
  office_key    TEXT NOT NULL,                  -- key in law/data/offices.json
  holder_id     INTEGER REFERENCES npc(npc_id), -- NULL for an off-screen holder
  holder_name   TEXT NOT NULL,
  appointed_by  INTEGER REFERENCES npc(npc_id),
  reason        TEXT NOT NULL DEFAULT '',
  start_gt      REAL NOT NULL
) STRICT;
CREATE INDEX office_term_office ON office_term(hold, office_key, start_gt);
CREATE INDEX office_term_holder ON office_term(holder_id) WHERE holder_id IS NOT NULL;

CREATE TABLE office_term_change (
  change_id      INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  term_id        INTEGER NOT NULL REFERENCES office_term(term_id),
  status         TEXT NOT NULL CHECK (status IN ('active','suspended','removed','resigned','replaced')),
  reason         TEXT NOT NULL DEFAULT '',
  cause_event_id INTEGER REFERENCES world_event(event_id),
  game_time      REAL NOT NULL
) STRICT;
CREATE INDEX office_term_change_term ON office_term_change(term_id, game_time);

CREATE VIEW v_office_term AS
SELECT t.*,
       COALESCE((SELECT c.status FROM office_term_change c
                 JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id AND c.game_time <= s2.cutoff_gt
                 WHERE c.term_id = t.term_id ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1), 'active') AS status
FROM office_term t JOIN v_timeline_scope s ON s.timeline_id = t.timeline_id AND t.start_gt <= s.cutoff_gt;

-- The latest term of each office in each hold (its status may be suspended or removed: the office is then not
-- exercised until someone is appointed).
CREATE VIEW v_office_now AS
SELECT t.* FROM v_office_term t
WHERE t.term_id = (SELECT t2.term_id FROM v_office_term t2 WHERE t2.hold = t.hold AND t2.office_key = t.office_key
                   ORDER BY t2.start_gt DESC, t2.term_id DESC LIMIT 1);

INSERT INTO schema_version(version, note) VALUES (34, 'legal J1: law changes and office terms');
