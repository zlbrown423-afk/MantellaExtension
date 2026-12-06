-- 040: Dragonsreach governance G1, "The Steward's Desk" (livingworld/governance/, plan doc
-- https://claude.ai/artifact/YNSq5kUpAXTqjBHXD2NsLo). New tables only: nothing existing is altered.
--
-- The player can hold an administrative post at a hold's court (an office_term row, migration 034). Petitions reach
-- the court from facts the world recorded; a petition's life is a chain of petition_change rows. A decision is one
-- choice (the player's, the steward's when a petition lapses, the Jarl's when it was referred) and never changes.
-- What a decision causes is a list of consequence rows, each applied once when it falls due (consequence_change).
-- Money moves only on the civic ledger (ledger_entry, migration 027); gov_ledger_tag says which budget line an entry
-- belongs to, so the append-only ledger never needs new kinds. The daily tick (gov_tick) works each game day once.
-- Everything is on the save timeline, so loading an older save hides what happened after it.

CREATE TABLE petition (
  petition_id        INTEGER PRIMARY KEY,
  timeline_id        INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold               TEXT NOT NULL,
  kind               TEXT NOT NULL,                      -- key in governance/data/governance.json "petitions"
  petitioner_id      INTEGER REFERENCES npc(npc_id),     -- NULL: someone the player has not met, or a group
  petitioner_name    TEXT NOT NULL,
  subject            TEXT NOT NULL,                      -- one line: what is asked
  options_json       TEXT NOT NULL CHECK (json_valid(options_json)),
  facts_json         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(facts_json)),
  cause_event_id     INTEGER REFERENCES world_event(event_id),
  parent_petition_id INTEGER REFERENCES petition(petition_id),
  dedupe_key         TEXT NOT NULL,
  created_gt         REAL NOT NULL,
  expires_gt         REAL NOT NULL,
  CHECK (expires_gt > created_gt)
) STRICT;
CREATE UNIQUE INDEX petition_once ON petition(timeline_id, hold, dedupe_key);
CREATE INDEX petition_hold ON petition(hold, created_gt);

CREATE TABLE petition_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  petition_id   INTEGER NOT NULL REFERENCES petition(petition_id),
  state         TEXT NOT NULL CHECK (state IN ('open','referred','decided','expired','withdrawn')),
  by_id         INTEGER REFERENCES npc(npc_id),
  option_key    TEXT,                                    -- referred: the option put to the Jarl
  reason        TEXT NOT NULL DEFAULT '',
  game_time     REAL NOT NULL
) STRICT;
CREATE INDEX petition_change_p ON petition_change(petition_id, game_time);

CREATE VIEW v_petition_change AS
SELECT c.* FROM petition_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_petition AS
SELECT p.*,
       (SELECT c.state FROM v_petition_change c WHERE c.petition_id = p.petition_id
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS state,
       (SELECT c.option_key FROM v_petition_change c WHERE c.petition_id = p.petition_id
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS state_option,
       (SELECT c.game_time FROM v_petition_change c WHERE c.petition_id = p.petition_id
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS state_gt
FROM petition p JOIN v_timeline_scope s ON s.timeline_id = p.timeline_id AND p.created_gt <= s.cutoff_gt;

CREATE TABLE gov_decision (
  decision_id   INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,
  petition_id   INTEGER REFERENCES petition(petition_id),
  option_key    TEXT NOT NULL,
  decided_by    INTEGER REFERENCES npc(npc_id),
  role          TEXT NOT NULL CHECK (role IN ('player','steward','jarl','rule')),
  authority     TEXT NOT NULL,                           -- why this person could decide ('clerk within 200 gold', ...)
  cost          INTEGER NOT NULL DEFAULT 0,              -- gold out of the court's purse (negative: gold in)
  conv_id       INTEGER REFERENCES conversation(conv_id),
  confirmed     INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0,1)),
  summary       TEXT NOT NULL,
  event_id      INTEGER REFERENCES world_event(event_id),
  dedupe_key    TEXT NOT NULL,
  game_time     REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX gov_decision_once ON gov_decision(timeline_id, dedupe_key);
CREATE INDEX gov_decision_petition ON gov_decision(petition_id);
CREATE TRIGGER gov_decision_no_update BEFORE UPDATE ON gov_decision BEGIN SELECT RAISE(ABORT,'gov_decision is append-only'); END;

CREATE VIEW v_gov_decision AS
SELECT d.* FROM gov_decision d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.game_time <= s.cutoff_gt;

CREATE TABLE consequence (
  consequence_id INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold           TEXT NOT NULL,
  decision_id    INTEGER REFERENCES gov_decision(decision_id),   -- NULL: caused by the weekly review
  kind           TEXT NOT NULL CHECK (kind IN ('ledger','regard','public','knowledge','petition','news',
                                               'assignment','office','limit')),
  params_json    TEXT NOT NULL CHECK (json_valid(params_json)),
  due_gt         REAL NOT NULL,
  dedupe_key     TEXT NOT NULL,
  created_gt     REAL NOT NULL,
  CHECK (due_gt >= created_gt)
) STRICT;
CREATE UNIQUE INDEX consequence_once ON consequence(timeline_id, dedupe_key);
CREATE INDEX consequence_due ON consequence(hold, due_gt);
CREATE TRIGGER consequence_no_update BEFORE UPDATE ON consequence BEGIN SELECT RAISE(ABORT,'consequence is append-only'); END;

CREATE TABLE consequence_change (
  change_id      INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  consequence_id INTEGER NOT NULL REFERENCES consequence(consequence_id),
  state          TEXT NOT NULL CHECK (state IN ('applied','skipped','failed')),
  detail         TEXT NOT NULL DEFAULT '',
  game_time      REAL NOT NULL
) STRICT;
CREATE INDEX consequence_change_c ON consequence_change(consequence_id);

CREATE VIEW v_consequence_change AS
SELECT c.* FROM consequence_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_consequence AS
SELECT q.*,
       (SELECT c.state FROM v_consequence_change c WHERE c.consequence_id = q.consequence_id
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS state
FROM consequence q JOIN v_timeline_scope s ON s.timeline_id = q.timeline_id AND q.created_gt <= s.cutoff_gt;

CREATE TABLE gov_ledger_tag (
  entry_id      INTEGER PRIMARY KEY REFERENCES ledger_entry(entry_id),
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  category      TEXT NOT NULL CHECK (category IN ('opening','tax','tariff','wages','garrison','works','relief','gift',
                                                  'compensation','charter','other')),
  budget_line   TEXT NOT NULL,
  decision_id   INTEGER REFERENCES gov_decision(decision_id)
) STRICT;
CREATE INDEX gov_ledger_tag_line ON gov_ledger_tag(budget_line);

CREATE TABLE assignment (
  assignment_id INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,
  decision_id   INTEGER REFERENCES gov_decision(decision_id),
  npc_id        INTEGER REFERENCES npc(npc_id),          -- NULL: an off-screen official or someone not met yet
  npc_name      TEXT NOT NULL,
  duty_key      TEXT NOT NULL,
  summary       TEXT NOT NULL,
  assigned_by   INTEGER REFERENCES npc(npc_id),
  due_gt        REAL NOT NULL,
  start_gt      REAL NOT NULL
) STRICT;
CREATE INDEX assignment_decision ON assignment(decision_id);

CREATE TABLE assignment_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  assignment_id INTEGER NOT NULL REFERENCES assignment(assignment_id),
  state         TEXT NOT NULL CHECK (state IN ('reassigned','done','failed','cancelled')),
  npc_id        INTEGER REFERENCES npc(npc_id),          -- reassigned: the new person
  npc_name      TEXT,
  detail        TEXT NOT NULL DEFAULT '',
  game_time     REAL NOT NULL
) STRICT;
CREATE INDEX assignment_change_a ON assignment_change(assignment_id);

CREATE VIEW v_assignment AS
SELECT a.assignment_id, a.timeline_id, a.hold, a.decision_id, a.duty_key, a.summary, a.assigned_by, a.due_gt, a.start_gt,
       COALESCE((SELECT c.npc_id FROM assignment_change c JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id
                 AND c.game_time <= s2.cutoff_gt WHERE c.assignment_id = a.assignment_id AND c.state = 'reassigned'
                 ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1), a.npc_id) AS npc_id,
       COALESCE((SELECT c.npc_name FROM assignment_change c JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id
                 AND c.game_time <= s2.cutoff_gt WHERE c.assignment_id = a.assignment_id AND c.state = 'reassigned'
                 ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1), a.npc_name) AS npc_name,
       (SELECT c.state FROM assignment_change c JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id
        AND c.game_time <= s2.cutoff_gt WHERE c.assignment_id = a.assignment_id AND c.state <> 'reassigned'
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS state
FROM assignment a JOIN v_timeline_scope s ON s.timeline_id = a.timeline_id AND a.start_gt <= s.cutoff_gt;

-- One worked game day per hold (period_gt = the day's end). A skipped stretch after a long absence is one row too.
CREATE TABLE gov_tick (
  tick_id       INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,
  period_gt     REAL NOT NULL,
  took_ms       REAL NOT NULL DEFAULT 0,
  counts_json   TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(counts_json)),
  worked_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
) STRICT;
CREATE UNIQUE INDEX gov_tick_once ON gov_tick(timeline_id, hold, period_gt);

CREATE VIEW v_gov_tick AS
SELECT t.* FROM gov_tick t JOIN v_timeline_scope s ON s.timeline_id = t.timeline_id AND t.period_gt <= s.cutoff_gt;

-- The player's record as an administrator, once a week (a cache the weekly review rebuilds).
CREATE TABLE admin_standing (
  standing_id   INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,
  player_id     INTEGER NOT NULL REFERENCES npc(npc_id),
  week          INTEGER NOT NULL,
  measures_json TEXT NOT NULL CHECK (json_valid(measures_json)),
  score         REAL NOT NULL CHECK (score BETWEEN -1 AND 1),
  band          TEXT NOT NULL CHECK (band IN ('commended','sound','doubtful','failing')),
  limit_gold    INTEGER NOT NULL CHECK (limit_gold >= 0),
  game_time     REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX admin_standing_once ON admin_standing(timeline_id, hold, player_id, week);

CREATE VIEW v_admin_standing AS
SELECT a.* FROM admin_standing a JOIN v_timeline_scope s ON s.timeline_id = a.timeline_id AND a.game_time <= s.cutoff_gt;

-- Short things to tell the player in game ("A petition has reached the steward's desk"), shown once.
CREATE TABLE gov_notice (
  notice_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  hold          TEXT NOT NULL,
  text          TEXT NOT NULL,
  created_gt    REAL NOT NULL
) STRICT;

CREATE VIEW v_gov_notice AS
SELECT n.* FROM gov_notice n JOIN v_timeline_scope s ON s.timeline_id = n.timeline_id AND n.created_gt <= s.cutoff_gt;

CREATE TABLE gov_notice_shown (
  notice_id     INTEGER PRIMARY KEY REFERENCES gov_notice(notice_id),
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  shown_gt      REAL NOT NULL
) STRICT;

CREATE VIEW v_gov_notice_shown AS
SELECT n.* FROM gov_notice_shown n JOIN v_timeline_scope s ON s.timeline_id = n.timeline_id AND n.shown_gt <= s.cutoff_gt;

INSERT INTO schema_version(version, note) VALUES (40, 'governance G1: petitions, decisions, consequences, treasury tags');
