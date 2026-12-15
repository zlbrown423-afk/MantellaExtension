-- 045: the Whiterun Crisis (livingworld/crisis/): the Thalmor's quarrel with Whiterun after the embassy.
--
-- What this holds and nothing else: how each power regards each other power and the player (a faction-level
-- ledger; what single people think stays in relationship/standing/political_position), where the crisis stands,
-- what the Thalmor have decided to do next, and every person held captive by anyone in it, where they are and how
-- they can still be brought back.
--
-- What people remember, know and gossip about is NOT here: every crisis event is a world_event of type
-- 'crisis.<kind>' with its witnesses, first-person memories and spreadable claims in the existing tables.
--
-- New tables only; nothing existing is altered. Every row is on the save timeline and every state is an
-- append-only change row read through a v_ view, so loading an older save shows the crisis as it was then.
-- 044 is left free for the event-driven storylines design (044_story) and 039 for the legal system.

-- One change in how one power regards another (or the player). from_party / to_party: thalmor, empire,
-- stormcloaks, whiterun, wardens, player. dimension: regard (dislike -1 .. like 1), trust (-1 .. 1),
-- respect (contempt -1 .. respect or fear 1), grievance (0 .. 1, an unanswered wrong they hold). value is the
-- level after the change; delta what moved it.
CREATE TABLE faction_stance_change (
  change_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  from_party   TEXT NOT NULL,
  to_party     TEXT NOT NULL,
  dimension    TEXT NOT NULL CHECK (dimension IN ('regard','trust','respect','grievance')),
  value        REAL NOT NULL CHECK (value BETWEEN -1 AND 1),
  delta        REAL NOT NULL DEFAULT 0,
  source       TEXT NOT NULL CHECK (source IN ('seed','event','decision','tick','admin')),
  reason       TEXT NOT NULL,
  event_id     INTEGER REFERENCES world_event(event_id),
  game_time    REAL NOT NULL,
  CHECK (from_party <> to_party)
) STRICT;
CREATE INDEX faction_stance_change_pair ON faction_stance_change(from_party, to_party, dimension, game_time);

CREATE VIEW v_faction_stance AS
SELECT c.* FROM faction_stance_change c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt
WHERE c.change_id = (SELECT c2.change_id FROM faction_stance_change c2
                     JOIN v_timeline_scope s2 ON s2.timeline_id = c2.timeline_id AND c2.game_time <= s2.cutoff_gt
                     WHERE c2.from_party = c.from_party AND c2.to_party = c.to_party AND c2.dimension = c.dimension
                     ORDER BY c2.game_time DESC, c2.change_id DESC LIMIT 1);

-- One change in where the crisis stands. phase: dormant (nothing started), diplomatic (envoys and demands),
-- presence (an encampment and patrols near Whiterun), hostilities (fighting has happened), settled (an agreement
-- holds), ended (one side withdrew or was driven off). pressure 0..1 is how hard the Thalmor are pushing.
CREATE TABLE crisis_change (
  change_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  crisis_key   TEXT NOT NULL,
  phase        TEXT NOT NULL CHECK (phase IN ('dormant','diplomatic','presence','hostilities','settled','ended')),
  pressure     REAL NOT NULL CHECK (pressure BETWEEN 0 AND 1),
  source       TEXT NOT NULL CHECK (source IN ('seed','event','decision','tick','admin')),
  reason       TEXT NOT NULL,
  event_id     INTEGER REFERENCES world_event(event_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX crisis_change_key ON crisis_change(crisis_key, game_time);

CREATE VIEW v_crisis AS
SELECT c.* FROM crisis_change c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt
WHERE c.change_id = (SELECT c2.change_id FROM crisis_change c2
                     JOIN v_timeline_scope s2 ON s2.timeline_id = c2.timeline_id AND c2.game_time <= s2.cutoff_gt
                     WHERE c2.crisis_key = c.crisis_key
                     ORDER BY c2.game_time DESC, c2.change_id DESC LIMIT 1);

-- A decision by one side (normally the Thalmor) about what to do next, made by the director's rules, never by a
-- model. kind: envoy, demand, offer_talks, encampment, patrol, reconnaissance, capture, prisoner_transfer,
-- rescue_own, exchange_offer, assault, withdraw, release_prisoner. The game carries it out when the player can
-- see it, or reports it done while they are away; until then it is only an intention.
CREATE TABLE crisis_move (
  move_id      INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  crisis_key   TEXT NOT NULL,
  actor        TEXT NOT NULL,
  kind         TEXT NOT NULL,
  target       TEXT,                              -- a place key, a person's npc_id as text, or a party
  reason       TEXT NOT NULL,
  doctrine     TEXT,                              -- the commander whose doctrine shaped it
  due_gt       REAL NOT NULL,
  decided_gt   REAL NOT NULL
) STRICT;
CREATE INDEX crisis_move_key ON crisis_move(crisis_key, decided_gt);

CREATE TABLE crisis_move_change (
  change_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  move_id      INTEGER NOT NULL REFERENCES crisis_move(move_id),
  status       TEXT NOT NULL CHECK (status IN ('planned','sent','happened','cancelled','lapsed')),
  reason       TEXT NOT NULL DEFAULT '',
  event_id     INTEGER REFERENCES world_event(event_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX crisis_move_change_move ON crisis_move_change(move_id, game_time);

CREATE VIEW v_crisis_move AS
SELECT m.*, st.status AS status, st.game_time AS status_gt, st.reason AS status_reason
FROM crisis_move m
JOIN v_timeline_scope s ON s.timeline_id = m.timeline_id AND m.decided_gt <= s.cutoff_gt
JOIN crisis_move_change st ON st.change_id = (
  SELECT c2.change_id FROM crisis_move_change c2
  JOIN v_timeline_scope s2 ON s2.timeline_id = c2.timeline_id AND c2.game_time <= s2.cutoff_gt
  WHERE c2.move_id = m.move_id ORDER BY c2.game_time DESC, c2.change_id DESC LIMIT 1);

-- A person held captive in the crisis: always the ORIGINAL npc row (never a copy), so their memories,
-- relationships and follower status stay theirs. kind: civilian, companion, envoy, soldier, commander.
-- captor: the party holding them. home: where they belong and go back to. follower_json: what the game reported
-- about their follower state when taken (restored by the game on release).
CREATE TABLE detainee (
  detainee_id   INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  crisis_key    TEXT NOT NULL,
  npc_id        INTEGER NOT NULL REFERENCES npc(npc_id),
  kind          TEXT NOT NULL CHECK (kind IN ('civilian','companion','envoy','soldier','commander')),
  captor        TEXT NOT NULL,
  occupation    TEXT,
  home          TEXT,
  follower_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(follower_json)),
  taken_gt      REAL NOT NULL,
  taken_at      TEXT,
  event_id      INTEGER REFERENCES world_event(event_id),
  game_key      TEXT
) STRICT;
CREATE INDEX detainee_npc ON detainee(npc_id, taken_gt);
CREATE UNIQUE INDEX detainee_key ON detainee(timeline_id, game_key) WHERE game_key IS NOT NULL;

-- Every change in one captivity. status: missing (gone, nobody knows where), in_transit (being moved),
-- held (at a known detention site), released (let go by the captor), rescued (freed by force or stealth),
-- exchanged (traded), escaped, home (back in their own life; the captivity is over). recovery_json lists the
-- routes still open (rescue, negotiate, exchange, ransom, wait_release) and must never be empty while the person
-- is still held: the code refuses to write such a row.
CREATE TABLE detainee_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  detainee_id   INTEGER NOT NULL REFERENCES detainee(detainee_id),
  status        TEXT NOT NULL CHECK (status IN ('missing','in_transit','held','released','rescued','exchanged',
                                                 'escaped','home')),
  location_key  TEXT,
  guards        INTEGER NOT NULL DEFAULT 0,
  recovery_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(recovery_json)),
  failed_rescues INTEGER NOT NULL DEFAULT 0,
  release_by_gt REAL,                          -- companions: the captor lets them go by this day if nothing else does
  reason        TEXT NOT NULL DEFAULT '',
  event_id      INTEGER REFERENCES world_event(event_id),
  game_time     REAL NOT NULL
) STRICT;
CREATE INDEX detainee_change_d ON detainee_change(detainee_id, game_time);

CREATE VIEW v_detainee AS
SELECT d.*, st.status AS status, st.location_key AS location_key, st.guards AS guards,
       st.recovery_json AS recovery_json, st.failed_rescues AS failed_rescues, st.release_by_gt AS release_by_gt,
       st.game_time AS status_gt
FROM detainee d
JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.taken_gt <= s.cutoff_gt
JOIN detainee_change st ON st.change_id = (
  SELECT c2.change_id FROM detainee_change c2
  JOIN v_timeline_scope s2 ON s2.timeline_id = c2.timeline_id AND c2.game_time <= s2.cutoff_gt
  WHERE c2.detainee_id = d.detainee_id ORDER BY c2.game_time DESC, c2.change_id DESC LIMIT 1);

INSERT INTO schema_version(version, note) VALUES (45, 'crisis: faction stances, crisis phase, planned moves, detainees');
