-- Memory integrity (2026-12-01 audit, doc WL1rkD93uEF247qCmeozeb).
--
-- 1. Correcting a misread event without deleting anything (perception/reclassify.py). A follower bumped in a
--    corridor was stored as an assault; when the player confirms it was not one, an ``event_reclass`` row says so
--    and ``event_reclass_effect`` lists every row it touched: memories and knowledge are hidden the usual way
--    (superseded by themselves), relationship and standing changes are marked void (the views skip them).
--    The event row and every original row stay; undoing a correction is another reclass row.
-- 2. Mission commitments (social/commitments.py): what a companion agreed to do with the player, their
--    objections and proposals, and the player's answers. Append-only like task_change, on the save timeline.

ALTER TABLE relationship_change ADD COLUMN void_reclass_id INTEGER;
ALTER TABLE standing_change ADD COLUMN void_reclass_id INTEGER;

CREATE TABLE event_reclass (
  reclass_id   INTEGER PRIMARY KEY,
  event_id     INTEGER NOT NULL REFERENCES world_event(event_id),
  old_intent   TEXT,
  new_intent   TEXT NOT NULL CHECK (new_intent IN ('intentional','ambiguous','accidental','collision','defensive')),
  reason       TEXT NOT NULL,
  source       TEXT NOT NULL CHECK (source IN ('player_confirmed','admin')),
  undo_of      INTEGER REFERENCES event_reclass(reclass_id),
  real_time    TEXT NOT NULL
) STRICT;
CREATE INDEX event_reclass_event ON event_reclass(event_id);

CREATE TABLE event_reclass_effect (
  reclass_id   INTEGER NOT NULL REFERENCES event_reclass(reclass_id),
  kind         TEXT NOT NULL CHECK (kind IN ('memory','knowledge','relationship_change','standing_change')),
  row_id       INTEGER NOT NULL,
  PRIMARY KEY (reclass_id, kind, row_id)
) STRICT;

CREATE TABLE commitment (
  commit_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL REFERENCES timeline(timeline_id),
  npc_id       INTEGER NOT NULL REFERENCES npc(npc_id),       -- who agreed
  leader_id    INTEGER NOT NULL REFERENCES npc(npc_id),       -- with whom (the player)
  mission      TEXT NOT NULL,                                 -- a short name ("Ratway reconnaissance")
  objective    TEXT NOT NULL,                                 -- what it is for, in a sentence
  tasks_json   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tasks_json)),
  conv_id      INTEGER REFERENCES conversation(conv_id),
  utt_id       INTEGER REFERENCES utterance(utt_id),          -- the line where they agreed
  created_gt   REAL NOT NULL
) STRICT;
CREATE INDEX commitment_npc ON commitment(npc_id, created_gt);

CREATE TABLE commitment_change (
  change_id    INTEGER PRIMARY KEY,
  commit_id    INTEGER NOT NULL REFERENCES commitment(commit_id),
  timeline_id  INTEGER NOT NULL REFERENCES timeline(timeline_id),
  kind         TEXT NOT NULL CHECK (kind IN ('agreed','objection','proposal','accepted','rejected','withdrawn','done')),
  text         TEXT NOT NULL DEFAULT '',
  by_id        INTEGER REFERENCES npc(npc_id),
  utt_id       INTEGER REFERENCES utterance(utt_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX commitment_change_commit ON commitment_change(commit_id, game_time);

-- 3. Established local knowledge from a seed file (social/data/riften.json): seed_applied learns a 'knowledge' kind.
CREATE TABLE seed_applied_032 (
  kind        TEXT NOT NULL CHECK (kind IN ('person', 'membership', 'relationship', 'knowledge')),
  key         TEXT NOT NULL,          -- knowledge: npc_id:fact key
  applied_gt  REAL NOT NULL,
  PRIMARY KEY (kind, key)
) STRICT;
INSERT INTO seed_applied_032 (kind, key, applied_gt) SELECT kind, key, applied_gt FROM seed_applied;
DROP TABLE seed_applied;
ALTER TABLE seed_applied_032 RENAME TO seed_applied;

-- The views as in 026, skipping changes a reclassification voided.
DROP VIEW v_relationship_raw;
CREATE VIEW v_relationship_raw AS
SELECT r.from_id, r.to_id, r.kinship, r.status,
       MAX(-1.0, MIN(1.0, r.trust        + COALESCE(SUM(json_extract(c.deltas_json, '$.trust')), 0))) AS trust,
       MAX(-1.0, MIN(1.0, r.affinity     + COALESCE(SUM(json_extract(c.deltas_json, '$.affinity')), 0))) AS affinity,
       MAX( 0.0, MIN(1.0, r.fear         + COALESCE(SUM(json_extract(c.deltas_json, '$.fear')), 0))) AS fear,
       MAX(-1.0, MIN(1.0, r.respect      + COALESCE(SUM(json_extract(c.deltas_json, '$.respect')), 0))) AS respect,
       MAX(-1.0, MIN(1.0,                  COALESCE(SUM(json_extract(c.deltas_json, '$.admiration')), 0))) AS admiration,
       MAX( 0.0, MIN(1.0,                  COALESCE(SUM(json_extract(c.deltas_json, '$.suspicion')), 0))) AS suspicion,
       MAX( 0.0, MIN(1.0, r.attraction   + COALESCE(SUM(json_extract(c.deltas_json, '$.attraction')), 0))) AS attraction,
       MAX( 0.0, MIN(1.0, r.familiarity  + COALESCE(SUM(json_extract(c.deltas_json, '$.familiarity')), 0))) AS familiarity,
       MAX( 0.0, MIN(1.0,                  COALESCE(SUM(json_extract(c.deltas_json, '$.intimacy')), 0))) AS intimacy,
       MAX( 0.0, MIN(1.0,                  COALESCE(SUM(json_extract(c.deltas_json, '$.commitment')), 0))) AS commitment,
       MAX(-1.0, MIN(1.0,                  COALESCE(SUM(json_extract(c.deltas_json, '$.satisfaction')), 0))) AS satisfaction,
       MAX( 0.0, MIN(1.0,                  COALESCE(SUM(json_extract(c.deltas_json, '$.jealousy')), 0))) AS jealousy
FROM relationship r
LEFT JOIN relationship_change c
  ON c.from_id = r.from_id AND c.to_id = r.to_id
 AND c.void_reclass_id IS NULL
 AND c.game_time <= (SELECT s.cutoff_gt FROM v_timeline_scope s WHERE s.timeline_id = c.timeline_id)
GROUP BY r.from_id, r.to_id;

DROP VIEW v_relationship;
CREATE VIEW v_relationship AS
SELECT r.from_id, r.to_id, r.kinship, r.status,
       MAX(-1.0, MIN(1.0, r.trust + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.trust')), 0)
           ELSE MAX(-0.4, MIN(0.4, 0.4 * COALESCE(SUM(json_extract(c.deltas_json, '$.trust')), 0)))
                + 0.6 * COALESCE(SUM(json_extract(c.deltas_json, '$.trust') * 30.0 / (30.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS trust,
       MAX(-1.0, MIN(1.0, r.affinity + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.affinity')), 0)
           ELSE MAX(-0.4, MIN(0.4, 0.35 * COALESCE(SUM(json_extract(c.deltas_json, '$.affinity')), 0)))
                + 0.65 * COALESCE(SUM(json_extract(c.deltas_json, '$.affinity') * 30.0 / (30.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS affinity,
       MAX(0.0, MIN(1.0, r.fear + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.fear')), 0)
           ELSE MAX(-0.2, MIN(0.2, 0.15 * COALESCE(SUM(json_extract(c.deltas_json, '$.fear')), 0)))
                + 0.85 * COALESCE(SUM(json_extract(c.deltas_json, '$.fear') * 7.0 / (7.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS fear,
       MAX(-1.0, MIN(1.0, r.respect + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.respect')), 0)
           ELSE MAX(-0.5, MIN(0.5, 0.5 * COALESCE(SUM(json_extract(c.deltas_json, '$.respect')), 0)))
                + 0.5 * COALESCE(SUM(json_extract(c.deltas_json, '$.respect') * 45.0 / (45.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS respect,
       MAX(-1.0, MIN(1.0, 0.0 + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.admiration')), 0)
           ELSE MAX(-0.4, MIN(0.4, 0.4 * COALESCE(SUM(json_extract(c.deltas_json, '$.admiration')), 0)))
                + 0.6 * COALESCE(SUM(json_extract(c.deltas_json, '$.admiration') * 30.0 / (30.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS admiration,
       MAX(0.0, MIN(1.0, 0.0 + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.suspicion')), 0)
           ELSE MAX(-0.25, MIN(0.25, 0.2 * COALESCE(SUM(json_extract(c.deltas_json, '$.suspicion')), 0)))
                + 0.8 * COALESCE(SUM(json_extract(c.deltas_json, '$.suspicion') * 10.0 / (10.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS suspicion,
       MAX(0.0, MIN(1.0, r.attraction + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.attraction')), 0)
           ELSE MAX(-0.3, MIN(0.3, 0.3 * COALESCE(SUM(json_extract(c.deltas_json, '$.attraction')), 0)))
                + 0.7 * COALESCE(SUM(json_extract(c.deltas_json, '$.attraction') * 20.0 / (20.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS attraction,
       MAX(0.0, MIN(1.0, r.familiarity + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.familiarity')), 0)
           ELSE MAX(-0.8, MIN(0.8, 0.6 * COALESCE(SUM(json_extract(c.deltas_json, '$.familiarity')), 0)))
                + 0.4 * COALESCE(SUM(json_extract(c.deltas_json, '$.familiarity') * 120.0 / (120.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS familiarity,
       MAX(0.0, MIN(1.0, 0.0 + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.intimacy')), 0)
           ELSE MAX(-0.4, MIN(0.4, 0.4 * COALESCE(SUM(json_extract(c.deltas_json, '$.intimacy')), 0)))
                + 0.6 * COALESCE(SUM(json_extract(c.deltas_json, '$.intimacy') * 30.0 / (30.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS intimacy,
       MAX(0.0, MIN(1.0, 0.0 + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.commitment')), 0)
           ELSE MAX(-0.4, MIN(0.4, 0.4 * COALESCE(SUM(json_extract(c.deltas_json, '$.commitment')), 0)))
                + 0.6 * COALESCE(SUM(json_extract(c.deltas_json, '$.commitment') * 30.0 / (30.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS commitment,
       MAX(-1.0, MIN(1.0, 0.0 + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.satisfaction')), 0)
           ELSE MAX(-0.3, MIN(0.3, 0.3 * COALESCE(SUM(json_extract(c.deltas_json, '$.satisfaction')), 0)))
                + 0.7 * COALESCE(SUM(json_extract(c.deltas_json, '$.satisfaction') * 20.0 / (20.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS satisfaction,
       MAX(0.0, MIN(1.0, 0.0 + CASE WHEN k.enabled = 0 OR k.now_gt IS NULL OR r.kinship IS NOT NULL OR r.status IN ('spouse','partner') THEN COALESCE(SUM(json_extract(c.deltas_json, '$.jealousy')), 0)
           ELSE MAX(-0.15, MIN(0.15, 0.1 * COALESCE(SUM(json_extract(c.deltas_json, '$.jealousy')), 0)))
                + 0.9 * COALESCE(SUM(json_extract(c.deltas_json, '$.jealousy') * 7.0 / (7.0 + MAX(0.0, k.now_gt - c.game_time - 3.0))), 0) END)) AS jealousy
FROM relationship r
CROSS JOIN fade_clock k
LEFT JOIN relationship_change c
  ON c.from_id = r.from_id AND c.to_id = r.to_id
 AND c.void_reclass_id IS NULL
 AND c.game_time <= (SELECT s.cutoff_gt FROM v_timeline_scope s WHERE s.timeline_id = c.timeline_id)
GROUP BY r.from_id, r.to_id;

DROP VIEW v_standing_raw;
CREATE VIEW v_standing_raw AS
SELECT c.holder_id, c.subject_id, c.domain,
       MAX(-1.0, MIN(1.0, SUM(c.delta))) AS value,
       COUNT(*) AS evidence,
       SUM(c.firsthand) AS firsthand,
       MAX(c.game_time) AS last_gt
FROM standing_change c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt
WHERE c.void_reclass_id IS NULL
GROUP BY c.holder_id, c.subject_id, c.domain;

DROP VIEW v_standing;
CREATE VIEW v_standing AS
SELECT c.holder_id, c.subject_id, c.domain,
       MAX(-1.0, MIN(1.0, CASE WHEN k.enabled = 0 OR k.now_gt IS NULL THEN SUM(c.delta)
           ELSE MAX(-0.4, MIN(0.4, 0.4 * SUM(c.delta)))
                + 0.6 * SUM(c.delta * (CASE WHEN c.firsthand = 1 THEN 40.0 ELSE 15.0 END)
                            / ((CASE WHEN c.firsthand = 1 THEN 40.0 ELSE 15.0 END)
                               + MAX(0.0, k.now_gt - c.game_time - 3.0))) END)) AS value,
       COUNT(*) AS evidence,
       SUM(c.firsthand) AS firsthand,
       MAX(c.game_time) AS last_gt
FROM standing_change c
JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt
CROSS JOIN fade_clock k
WHERE c.void_reclass_id IS NULL
GROUP BY c.holder_id, c.subject_id, c.domain;

INSERT INTO schema_version(version, note) VALUES (32, 'memory integrity: event reclassification audit, mission commitments');
