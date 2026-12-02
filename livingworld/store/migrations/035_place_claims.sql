-- World grounding (livingworld/grounding/): place names said in conversation that the game does not have.
--
-- A row is one time someone said such a name ("Try the Beanery"). It is a claim with an author, never a place:
-- nothing here makes the Beanery exist. ``origin_claim_id`` points at the first time anyone on this timeline said
-- the name, so "Mjoll repeated what Dirge said" is the row's own speaker plus its origin's speaker.
-- ``intent`` is the speaker's own (read by their memory extraction, no extra AI call): 'lie' and 'story' keep a
-- deliberate invention as deception; 'sincere' is an honest mistake (in practice an AI-made name).
-- ``exists_in_game`` stays 0 unless a later scan of the installed game finds the name (a mod added it).
-- Additive only: no existing row is changed. Timeline isolation through v_timeline_scope like every other table.

CREATE TABLE place_claim (
  claim_id        INTEGER PRIMARY KEY,
  timeline_id     INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  name            TEXT NOT NULL,                 -- as said ("the Beanery")
  name_key        TEXT NOT NULL,                 -- grounding.gazetteer.norm(name) ("beanery")
  settlement      TEXT,                          -- the town the speaker was in, when known
  said_by_id      INTEGER NOT NULL REFERENCES npc(npc_id),
  origin_claim_id INTEGER REFERENCES place_claim(claim_id),   -- NULL: this row is the first time it was said
  conv_id         INTEGER REFERENCES conversation(conv_id),
  utt_id          INTEGER REFERENCES utterance(utt_id),
  heard_by_json   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(heard_by_json)),
  intent          TEXT NOT NULL DEFAULT 'unknown' CHECK (intent IN ('unknown','sincere','lie','joke','story')),
  exists_in_game  INTEGER NOT NULL DEFAULT 0 CHECK (exists_in_game IN (0,1)),
  source          TEXT NOT NULL DEFAULT 'live' CHECK (source IN ('live','backfill')),
  game_time       REAL NOT NULL
) STRICT;
CREATE INDEX place_claim_key ON place_claim(name_key, game_time);
CREATE INDEX place_claim_conv ON place_claim(conv_id);

-- How far the one-time scan of older lines has read (utterance ids), so it never runs twice.
CREATE TABLE place_claim_scan (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  last_utt_id INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE VIEW v_place_claim AS
SELECT c.* FROM place_claim c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

INSERT INTO schema_version(version, note) VALUES (35, 'world grounding: attributed place claims for places the game does not have');
