-- 042: autonomous social scenes (livingworld/social/scenes/, design doc
-- https://claude.ai/artifact/1uzNQCPqoLCtYb7uLwihcQ). 039 stays reserved for law J2.
--
-- A social scene is a gathering of NPCs talking among themselves after the player stepped back. Its lines are the
-- utterance rows of the conversation that carries it (conv_id), its memories come from the usual per-NPC extraction
-- of that conversation, and relationship changes go to relationship_change (reason 'social_scene'). These two tables
-- only hold what the scene itself needs: who is in it, how engaged they are, and why it ended.
-- Every row is on the save timeline: a scene from a save the player left is invisible after the load.

CREATE TABLE social_scene (
  scene_id      INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  conv_id       INTEGER REFERENCES conversation(conv_id),
  origin        TEXT NOT NULL CHECK (origin IN ('step_back','radiant')),
  location      TEXT NOT NULL,
  status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','ended')),
  end_reason    TEXT CHECK (end_reason IN ('quiet','left','cap_lines','cap_time','player','player_left_area',
                                           'combat','reload','error','flag_off','conversation_ended')),
  subject       TEXT,
  lines         INTEGER NOT NULL DEFAULT 0,
  silent_ticks  INTEGER NOT NULL DEFAULT 0,
  started_gt    REAL NOT NULL,
  ended_gt      REAL,
  last_turn_at  TEXT,
  started_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
) STRICT;

CREATE TABLE social_scene_member (
  scene_id      INTEGER NOT NULL REFERENCES social_scene(scene_id),
  npc_id        INTEGER NOT NULL REFERENCES npc(npc_id),
  joined_gt     REAL NOT NULL,
  left_gt       REAL,
  left_reason   TEXT,
  engagement    REAL NOT NULL DEFAULT 0.6 CHECK (engagement BETWEEN 0 AND 1),
  lines         INTEGER NOT NULL DEFAULT 0,
  last_line_seq INTEGER,
  PRIMARY KEY (scene_id, npc_id)
) STRICT;

CREATE INDEX social_scene_by_conv ON social_scene(conv_id);

-- v0.1: one open (active or suspended) scene per timeline; dropped when several scenes can run at once
CREATE UNIQUE INDEX social_scene_one_open ON social_scene(timeline_id) WHERE status <> 'ended';

-- the last time each unordered pair of NPCs shared a scene, on the active timeline (pair cooldowns)
CREATE VIEW v_social_pair_last AS
SELECT MIN(a.npc_id, b.npc_id) AS npc_a, MAX(a.npc_id, b.npc_id) AS npc_b,
       MAX(COALESCE(s.ended_gt, s.started_gt)) AS last_gt
FROM social_scene s
JOIN v_timeline_scope sc ON sc.timeline_id = s.timeline_id AND s.started_gt <= sc.cutoff_gt
JOIN social_scene_member a ON a.scene_id = s.scene_id
JOIN social_scene_member b ON b.scene_id = s.scene_id AND b.npc_id > a.npc_id
GROUP BY MIN(a.npc_id, b.npc_id), MAX(a.npc_id, b.npc_id);

INSERT INTO schema_version(version, note) VALUES (42, 'autonomous social scenes');
