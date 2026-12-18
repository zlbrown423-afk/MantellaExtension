-- 046: companion initiative (livingworld/initiative/): companions speaking up on their own.
-- 039 is reserved for law J2 and 044 for event-driven storylines.
--
-- An initiative_remark is one remark the server chose for a companion: why (category, topic_key), the facts it
-- rested on, and how it was meant (remark or question). The row never changes; what became of it is a chain of
-- initiative_remark_change rows: offered -> started -> spoken (with the line said) -> answered / unanswered, or
-- dropped (the game never started the conversation). Every row is on the save timeline, so loading an older save
-- forgets remarks made after it and the same occasion may come up again on the new branch.

CREATE TABLE initiative_remark (
  remark_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  npc_id       INTEGER REFERENCES npc(npc_id),          -- NULL: a companion the store has never met in talk
  speaker_name TEXT NOT NULL,
  category     TEXT NOT NULL,                           -- occasions.CATEGORIES
  topic_key    TEXT NOT NULL,                           -- duplicate suppression ('arrive:riften', 'utt:812' ...)
  kind         TEXT NOT NULL CHECK (kind IN ('remark','question')),
  location     TEXT NOT NULL DEFAULT '',
  facts_json   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(facts_json)),
  score        REAL NOT NULL DEFAULT 0,
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX initiative_remark_npc ON initiative_remark(npc_id, game_time);
CREATE INDEX initiative_remark_topic ON initiative_remark(topic_key, game_time);

CREATE TABLE initiative_remark_change (
  change_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  remark_id    INTEGER NOT NULL REFERENCES initiative_remark(remark_id),
  state        TEXT NOT NULL CHECK (state IN ('offered','started','spoken','answered','unanswered','dropped')),
  text         TEXT NOT NULL DEFAULT '',                -- spoken: the line the companion said
  conv_id      INTEGER REFERENCES conversation(conv_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX initiative_remark_change_remark ON initiative_remark_change(remark_id, game_time);

CREATE VIEW v_initiative_remark AS
SELECT r.*,
       (SELECT c.state FROM initiative_remark_change c JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id
          AND c.game_time <= s2.cutoff_gt WHERE c.remark_id = r.remark_id
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS state,
       (SELECT c.text FROM initiative_remark_change c JOIN v_timeline_scope s2 ON s2.timeline_id = c.timeline_id
          AND c.game_time <= s2.cutoff_gt WHERE c.remark_id = r.remark_id AND c.state = 'spoken'
        ORDER BY c.change_id DESC LIMIT 1) AS said
FROM initiative_remark r JOIN v_timeline_scope s ON s.timeline_id = r.timeline_id AND r.game_time <= s.cutoff_gt;

CREATE TRIGGER initiative_remark_no_update BEFORE UPDATE ON initiative_remark BEGIN SELECT RAISE(ABORT,'initiative_remark is append-only'); END;
CREATE TRIGGER initiative_remark_change_no_update BEFORE UPDATE ON initiative_remark_change BEGIN SELECT RAISE(ABORT,'initiative_remark_change is append-only'); END;

INSERT INTO schema_version(version, note) VALUES (46, 'companion initiative: remarks companions make on their own');
