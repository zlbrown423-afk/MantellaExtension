-- 047: dynamic bounty, arrest and lawful hostility, phase E1 (livingworld/enforce/; design doc
-- https://claude.ai/artifact/W67gsdkgbwb63WpDT7WYyf, revision 2 with the eight E1 amendments).
--
-- What this holds and nothing else: warrants for NPCs (with their charges and who knows of them), commissions that
-- give someone authority to arrest, arrest encounters and their steps, the legal ruling on each use of force, each
-- follower's decision on an order (willingness, belief and outcome kept in separate columns), bystander
-- interventions, what each witness of an encounter actually saw, and an audit ledger for Mantella's ReportCrime and
-- AbsolveCrime calls.
--
-- What is NOT here: the player's vanilla bounty itself (the game keeps it; the ledger records only what Living World
-- passed to the game and why), memories and gossip (world_event, event_witness and memory rows as everywhere else),
-- and evidence matters (migration 033, which this layer only feeds).
--
-- New tables only; nothing existing is altered. Every row carries timeline_id and is read through a v_ view that
-- hides rows after the save point, so loading an older save shows enforcement as it was then. State that changes
-- (a warrant served, a ledger entry absolved, a commission revoked) is an append-only change row.
--
-- Numbering: 044 is reserved for the event-driven storylines design (044_story) and 039 for legal court cases (J2);
-- 045 and 046 are taken. This is the next number nobody has claimed.
--
-- Severity words: law severity is S1..S5 (law/data/offenses.json). Resistance is R0..R6 and force F0..F3; neither
-- ever uses the letter S. A warrant's basis_severity is the severity of the ORIGINAL offence, which alone sets the
-- force allowed against a fleeing suspect; charges added later for evading or resisting arrest keep their own
-- charge_severity and never change basis_severity.

-- One warrant for one person in one hold. basis: probable_cause (an evidence matter supports who did it),
-- sighting (the issuing guard saw the crime and the severity allows arrest without a court), court (an office
-- holder ordered it), escape (the suspect got away from a lawful arrest). lapse_gt: issued_gt + 10 days unless a
-- court set another; whether a warrant is live is worked out from the time, so a reload restores it.
CREATE TABLE warrant (
  warrant_id     INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  subject_id     INTEGER NOT NULL REFERENCES npc(npc_id),
  hold           TEXT NOT NULL,
  basis          TEXT NOT NULL CHECK (basis IN ('probable_cause','sighting','court','escape')),
  basis_offense  TEXT NOT NULL,
  basis_severity TEXT NOT NULL CHECK (basis_severity IN ('S1','S2','S3','S4','S5')),
  issued_by_id   INTEGER REFERENCES npc(npc_id),
  matter_id      INTEGER REFERENCES matter(matter_id),
  event_id       INTEGER REFERENCES world_event(event_id),
  encounter_id   INTEGER,                       -- the encounter it came from (escape warrants)
  reason         TEXT NOT NULL,
  issued_gt      REAL NOT NULL,
  lapse_gt       REAL NOT NULL,
  CHECK (lapse_gt > issued_gt)
) STRICT;
CREATE INDEX warrant_subject ON warrant(subject_id, hold, issued_gt);

-- Every charge on a warrant. role 'basis' is an original offence (its severity can be the basis); role 'added' is a
-- charge that came from the encounter itself (evading_arrest, resisting_arrest, assault on the officer...).
CREATE TABLE warrant_charge (
  charge_id       INTEGER PRIMARY KEY,
  timeline_id     INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  warrant_id      INTEGER NOT NULL REFERENCES warrant(warrant_id),
  offense_key     TEXT NOT NULL,
  charge_severity TEXT NOT NULL CHECK (charge_severity IN ('S1','S2','S3','S4','S5')),
  role            TEXT NOT NULL CHECK (role IN ('basis','added')),
  encounter_id    INTEGER,
  reason          TEXT NOT NULL,
  added_gt        REAL NOT NULL
) STRICT;
CREATE INDEX warrant_charge_warrant ON warrant_charge(warrant_id, added_gt);

-- active, served (custody), withdrawn (an official took it back), superseded (replaced by another warrant).
-- Lapse is not a status: it is lapse_gt against the time asked about.
CREATE TABLE warrant_change (
  change_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  warrant_id   INTEGER NOT NULL REFERENCES warrant(warrant_id),
  status       TEXT NOT NULL CHECK (status IN ('active','served','withdrawn','superseded')),
  by_id        INTEGER REFERENCES npc(npc_id),
  encounter_id INTEGER,
  reason       TEXT NOT NULL,
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX warrant_change_warrant ON warrant_change(warrant_id, game_time);

-- Who knows a warrant exists, and how they came to know it.
CREATE TABLE warrant_knower (
  knower_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  warrant_id   INTEGER NOT NULL REFERENCES warrant(warrant_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  how          TEXT NOT NULL CHECK (how IN ('issued','told','read','briefed')),
  told_by_id   INTEGER REFERENCES npc(npc_id),
  learned_gt   REAL NOT NULL,
  CHECK ((how = 'told') = (told_by_id IS NOT NULL))
) STRICT;
CREATE INDEX warrant_knower_npc ON warrant_knower(npc_id, learned_gt);

-- Authority to arrest that guard service does not already give: a Warden inside the charter, a written commission.
CREATE TABLE commission (
  commission_id INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  holder_id     INTEGER NOT NULL REFERENCES npc(npc_id),
  hold          TEXT NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN ('warden_charter','written','deputised')),
  granted_by_id INTEGER REFERENCES npc(npc_id),
  reason        TEXT NOT NULL,
  from_gt       REAL NOT NULL,
  until_gt      REAL,
  CHECK (until_gt IS NULL OR until_gt > from_gt)
) STRICT;
CREATE TABLE commission_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  commission_id INTEGER NOT NULL REFERENCES commission(commission_id),
  status        TEXT NOT NULL CHECK (status IN ('active','revoked')),
  reason        TEXT NOT NULL,
  game_time     REAL NOT NULL
) STRICT;

-- One arrest attempt. basis_severity copies the warrant's (or the offence seen in progress); 'unknown' when the
-- record did not say, which the force rules treat as S1 (least force) and mark provisional.
CREATE TABLE arrest (
  encounter_id   INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  enforcer_id    INTEGER NOT NULL REFERENCES npc(npc_id),
  suspect_id     INTEGER NOT NULL REFERENCES npc(npc_id),
  warrant_id     INTEGER REFERENCES warrant(warrant_id),
  seen_offense   TEXT,                          -- the crime in progress the enforcer saw, when there is no warrant
  hold           TEXT,
  location       TEXT,
  basis_severity TEXT NOT NULL CHECK (basis_severity IN ('S1','S2','S3','S4','S5','unknown')),
  authority      TEXT,                          -- what authority the enforcer held (NULL = none found)
  opened_gt      REAL NOT NULL,
  CHECK (enforcer_id <> suspect_id)
) STRICT;
CREATE INDEX arrest_suspect ON arrest(suspect_id, opened_gt);

-- One thing that happened in an encounter, in order. resistance and force are the levels after the step.
-- initiated_gt: when an act (a swing, a cast) began; landed_gt: when it hit (NULL for a miss or a non-blow).
-- armed: a weapon is drawn (a drawn weapon is never by itself an attack). provisional_json lists every value
-- that was missing and filled by a documented provisional policy.
CREATE TABLE arrest_step (
  step_id          INTEGER PRIMARY KEY,
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  encounter_id     INTEGER NOT NULL REFERENCES arrest(encounter_id),
  seq              INTEGER NOT NULL,
  kind             TEXT NOT NULL,
  actor_id         INTEGER REFERENCES npc(npc_id),
  target_id        INTEGER REFERENCES npc(npc_id),
  resistance       TEXT NOT NULL CHECK (resistance IN ('R0','R1','R2','R3','R4','R5','R6')),
  armed            INTEGER NOT NULL DEFAULT 0 CHECK (armed IN (0,1)),
  warnings         INTEGER NOT NULL DEFAULT 0,
  force            TEXT CHECK (force IN ('F0','F1','F2','F3')),
  initiated_gt     REAL,
  landed_gt        REAL,
  event_id         INTEGER REFERENCES world_event(event_id),
  note             TEXT NOT NULL DEFAULT '',
  provisional_json TEXT NOT NULL DEFAULT '[]',
  game_time        REAL NOT NULL,
  UNIQUE (encounter_id, seq)
) STRICT;

-- The legal ruling on one act of force (or on the demand itself). ruling: lawful, excessive, unlawful,
-- self_defence (force used back against unlawful or excessive force), noted (a blow already under way when the
-- suspect yielded: recorded, not excessive). failed_test: the first of authority, grounds, procedure, proportion to
-- fail. provisional = 1 when a missing value was filled by a provisional policy (see provisional_json on the step).
CREATE TABLE force_ruling (
  ruling_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  encounter_id  INTEGER NOT NULL REFERENCES arrest(encounter_id),
  step_id       INTEGER REFERENCES arrest_step(step_id),
  subject_id    INTEGER NOT NULL REFERENCES npc(npc_id),   -- whose act is ruled on
  ruling        TEXT NOT NULL CHECK (ruling IN ('lawful','excessive','unlawful','self_defence','noted')),
  failed_test   TEXT CHECK (failed_test IN ('authority','grounds','procedure','proportion')),
  allowed_force TEXT CHECK (allowed_force IN ('F0','F1','F2','F3')),
  used_force    TEXT CHECK (used_force IN ('F0','F1','F2','F3')),
  reasons_json  TEXT NOT NULL DEFAULT '[]',
  provisional   INTEGER NOT NULL DEFAULT 0 CHECK (provisional IN (0,1)),
  matter_id     INTEGER REFERENCES matter(matter_id),
  game_time     REAL NOT NULL
) STRICT;
CREATE INDEX force_ruling_encounter ON force_ruling(encounter_id, game_time);

-- What one witness of an encounter saw: from which step on (partial = 1 when they missed the start), and the
-- conclusion they drew from it, which may be wrong.
CREATE TABLE arrest_witness (
  witness_row  INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  encounter_id INTEGER NOT NULL REFERENCES arrest(encounter_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  from_seq     INTEGER NOT NULL,
  partial      INTEGER NOT NULL CHECK (partial IN (0,1)),
  thinks_struck_first INTEGER REFERENCES npc(npc_id),
  recollection TEXT NOT NULL,
  mem_id       INTEGER REFERENCES memory(mem_id),
  game_time    REAL NOT NULL
) STRICT;

-- One follower's (or bystander's) decision about an order or a situation. The three judgements are separate
-- columns and never derived from each other: willingness (-1..1, with its band), belief (justified / doubtful /
-- wrong, with what it rests on), and the legal ruling (a link to force_ruling, when one exists). ordered_by_id NULL =
-- no order (an independent intervention). action is what the belief is about: attack, arrest or intervene (stop a
-- crime in progress), because being right to stop a crime is not being right to arrest.
CREATE TABLE order_decision (
  decision_id      INTEGER PRIMARY KEY,
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  follower_id      INTEGER NOT NULL REFERENCES npc(npc_id),
  target_id        INTEGER REFERENCES npc(npc_id),
  ordered_by_id    INTEGER REFERENCES npc(npc_id),
  action           TEXT NOT NULL CHECK (action IN ('attack','arrest','intervene')),
  belief           TEXT NOT NULL CHECK (belief IN ('justified','doubtful','wrong')),
  belief_basis     TEXT NOT NULL,
  willingness      REAL NOT NULL CHECK (willingness BETWEEN -1 AND 1),
  band             TEXT NOT NULL CHECK (band IN ('willing','torn','unwilling')),
  outcome          TEXT NOT NULL CHECK (outcome IN ('comply','comply_nonlethal','refuse_explain','refuse_defend',
                                                    'intervene','leave_service','report')),
  force_cap        TEXT NOT NULL CHECK (force_cap IN ('F0','F1','F2','F3')),
  factors_json     TEXT NOT NULL,
  provisional_json TEXT NOT NULL DEFAULT '[]',
  ruling_id        INTEGER REFERENCES force_ruling(ruling_id),
  cites_warrant_id INTEGER REFERENCES warrant(warrant_id),
  cites_know_id    INTEGER REFERENCES knowledge(know_id),
  supersedes_id    INTEGER REFERENCES order_decision(decision_id),
  source           TEXT NOT NULL CHECK (source IN ('tool_call','words','dev','sim','test')),
  conv_id          INTEGER,
  game_time        REAL NOT NULL
) STRICT;
CREATE INDEX order_decision_follower ON order_decision(follower_id, game_time);

-- A bystander's response to an encounter (at most three are judged per encounter).
CREATE TABLE intervention (
  intervention_id INTEGER PRIMARY KEY,
  timeline_id     INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  encounter_id    INTEGER NOT NULL REFERENCES arrest(encounter_id),
  bystander_id    INTEGER NOT NULL REFERENCES npc(npc_id),
  belief          TEXT NOT NULL CHECK (belief IN ('justified','doubtful','wrong')),
  belief_basis    TEXT NOT NULL,
  outcome         TEXT NOT NULL CHECK (outcome IN ('assist_enforcer','defend_suspect','stay_out','report')),
  reasons_json    TEXT NOT NULL,
  game_time       REAL NOT NULL
) STRICT;

-- The audit ledger for Mantella's ReportCrime and AbsolveCrime. One row per call Living World saw, sent or not.
-- charge, crime faction, amount and reason are fixed in one row; an absolve names the exact report entry it reverses
-- (reverses_entry_id) or says it has none. crime_faction 'unknown' when the game did not say which guard faction
-- it was (never guessed). amount_requested is what the AI asked; amount_applied what went to the game (0 if
-- dropped).
CREATE TABLE bounty_entry (
  entry_id          INTEGER PRIMARY KEY,
  timeline_id       INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  kind              TEXT NOT NULL CHECK (kind IN ('report','absolve')),
  subject_id        INTEGER REFERENCES npc(npc_id),      -- the player
  reporter_id       INTEGER REFERENCES npc(npc_id),      -- who made the call (NULL = not known)
  guard_id          INTEGER REFERENCES npc(npc_id),      -- whose crime faction the game uses
  crime_faction     TEXT NOT NULL,
  crime_plugin      TEXT,
  charge            TEXT NOT NULL,
  amount_requested  INTEGER NOT NULL,
  amount_applied    INTEGER NOT NULL CHECK (amount_applied >= 0),
  reason            TEXT NOT NULL,
  reverses_entry_id INTEGER REFERENCES bounty_entry(entry_id),
  sent              INTEGER NOT NULL CHECK (sent IN (0,1)),
  drop_reason       TEXT,
  conv_id           INTEGER,
  game_time         REAL NOT NULL,
  CHECK (kind = 'absolve' OR reverses_entry_id IS NULL),
  CHECK (sent = 1 OR amount_applied = 0)
) STRICT;
CREATE INDEX bounty_entry_faction ON bounty_entry(crime_faction, game_time);

-- open (counts towards the bounty), absolved (an absolve entry reversed it), voided (an audit correction; the game
-- side of a void is E3's).
CREATE TABLE bounty_entry_change (
  change_id   INTEGER PRIMARY KEY,
  timeline_id INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  entry_id    INTEGER NOT NULL REFERENCES bounty_entry(entry_id),
  status      TEXT NOT NULL CHECK (status IN ('open','absolved','voided')),
  by_entry_id INTEGER REFERENCES bounty_entry(entry_id),
  reason      TEXT NOT NULL,
  game_time   REAL NOT NULL
) STRICT;
CREATE INDEX bounty_entry_change_entry ON bounty_entry_change(entry_id, game_time);

-- Children are never a warrant's subject, an encounter's party, a decision's follower or target, or a bystander.
-- The Python layer refuses first (store/minors.is_child also flags the npc row); these triggers hold the line for
-- any row written another way.
CREATE TRIGGER warrant_no_child BEFORE INSERT ON warrant
WHEN (SELECT is_child FROM npc WHERE npc_id = NEW.subject_id) = 1
BEGIN SELECT RAISE(ABORT, 'children are never subject to warrants'); END;
CREATE TRIGGER arrest_no_child BEFORE INSERT ON arrest
WHEN (SELECT MAX(is_child) FROM npc WHERE npc_id IN (NEW.enforcer_id, NEW.suspect_id)) = 1
BEGIN SELECT RAISE(ABORT, 'children are never party to an arrest'); END;
CREATE TRIGGER order_decision_no_child BEFORE INSERT ON order_decision
WHEN (SELECT MAX(is_child) FROM npc WHERE npc_id IN (NEW.follower_id, NEW.target_id)) = 1
BEGIN SELECT RAISE(ABORT, 'children are never in an order decision'); END;
CREATE TRIGGER intervention_no_child BEFORE INSERT ON intervention
WHEN (SELECT is_child FROM npc WHERE npc_id = NEW.bystander_id) = 1
BEGIN SELECT RAISE(ABORT, 'children never intervene'); END;
CREATE TRIGGER arrest_witness_no_child BEFORE INSERT ON arrest_witness
WHEN (SELECT is_child FROM npc WHERE npc_id = NEW.npc_id) = 1
BEGIN SELECT RAISE(ABORT, 'children are never encounter witnesses'); END;

-- ---- views on the save timeline ----
CREATE VIEW v_warrant AS
SELECT w.*,
       COALESCE((SELECT c.status FROM warrant_change c
                 JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id AND c.game_time <= s2.cutoff_gt
                 WHERE c.warrant_id = w.warrant_id ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1), 'active') AS status
FROM warrant w
JOIN v_timeline_scope s ON s.timeline_id = w.timeline_id AND w.issued_gt <= s.cutoff_gt;

CREATE VIEW v_warrant_charge AS
SELECT c.* FROM warrant_charge c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.added_gt <= s.cutoff_gt;

CREATE VIEW v_warrant_change AS
SELECT c.* FROM warrant_change c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_warrant_knower AS
SELECT k.* FROM warrant_knower k
JOIN v_timeline_scope s ON s.timeline_id = k.timeline_id AND k.learned_gt <= s.cutoff_gt;

CREATE VIEW v_commission AS
SELECT m.*,
       COALESCE((SELECT c.status FROM commission_change c
                 JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id AND c.game_time <= s2.cutoff_gt
                 WHERE c.commission_id = m.commission_id ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1),
                'active') AS status
FROM commission m
JOIN v_timeline_scope s ON s.timeline_id = m.timeline_id AND m.from_gt <= s.cutoff_gt;

CREATE VIEW v_arrest AS
SELECT e.* FROM arrest e
JOIN v_timeline_scope s ON s.timeline_id = e.timeline_id AND e.opened_gt <= s.cutoff_gt;

CREATE VIEW v_arrest_step AS
SELECT t.* FROM arrest_step t
JOIN v_timeline_scope s ON s.timeline_id = t.timeline_id AND t.game_time <= s.cutoff_gt;

CREATE VIEW v_force_ruling AS
SELECT r.* FROM force_ruling r
JOIN v_timeline_scope s ON s.timeline_id = r.timeline_id AND r.game_time <= s.cutoff_gt;

CREATE VIEW v_arrest_witness AS
SELECT w.* FROM arrest_witness w
JOIN v_timeline_scope s ON s.timeline_id = w.timeline_id AND w.game_time <= s.cutoff_gt;

CREATE VIEW v_order_decision AS
SELECT d.* FROM order_decision d
JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.game_time <= s.cutoff_gt;

CREATE VIEW v_intervention AS
SELECT i.* FROM intervention i
JOIN v_timeline_scope s ON s.timeline_id = i.timeline_id AND i.game_time <= s.cutoff_gt;

CREATE VIEW v_bounty_entry AS
SELECT b.*,
       COALESCE((SELECT c.status FROM bounty_entry_change c
                 JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id AND c.game_time <= s2.cutoff_gt
                 WHERE c.entry_id = b.entry_id ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1),
                CASE WHEN b.kind = 'report' AND b.sent = 1 THEN 'open' ELSE NULL END) AS status
FROM bounty_entry b
JOIN v_timeline_scope s ON s.timeline_id = b.timeline_id AND b.game_time <= s.cutoff_gt;

INSERT INTO schema_version(version, note) VALUES (47, 'enforcement E1: warrants, arrests, force rulings, order decisions, bounty ledger');
