-- 043: the courier and autonomous summons network (livingworld/courier/, design doc
-- https://claude.ai/artifact/2DCCBcZnpLRFFJEfFZXg5t). 039 is reserved for law J2 and 042 for social scenes.
--
-- A courier_message is one letter an NPC decided to send the player. The row never changes; its life is a chain of
-- courier_message_change rows (queued -> dispatched -> delivered -> read / accepted / deferred / declined / replied
-- -> met / missed / ignored; or expired, failed, lost, withdrawn). Every row is on the save timeline, so loading an
-- older save shows the correspondence as it stood then, and the same decision is made again (no duplicates).
--
-- private_note is the sender's own reason, for their prompt when the player comes; it is never shown in a letter.

CREATE TABLE courier_message (
  msg_id          INTEGER PRIMARY KEY,
  timeline_id     INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  sender_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  recipient_id    INTEGER NOT NULL REFERENCES npc(npc_id),
  category        TEXT NOT NULL CHECK (category IN ('personal','political','royal_summons','military_dispatch',
                                                    'diplomatic_invitation','counsel','warning','emergency',
                                                    'private_meeting')),
  urgency         INTEGER NOT NULL CHECK (urgency BETWEEN 1 AND 4),   -- 1 routine, 2 important, 3 urgent, 4 critical
  reason_kind     TEXT NOT NULL,                  -- the occasion rule that found it ('political_move', 'absence', ...)
  reason_key      TEXT NOT NULL,                  -- stable: the same occasion never makes a second letter
  topic_key       TEXT NOT NULL DEFAULT '',       -- for duplicate suppression across occasions ('issue:ceasefire')
  subject         TEXT NOT NULL,                  -- public: what the letter is about
  body            TEXT NOT NULL,                  -- the letter as the player reads it
  private_note    TEXT NOT NULL DEFAULT '',       -- the sender's own reason (prompt only)
  meeting_place   TEXT,
  response_required INTEGER NOT NULL DEFAULT 0 CHECK (response_required IN (0,1)),
  event_id        INTEGER REFERENCES world_event(event_id),
  link_kind       TEXT,                           -- an existing record the delivery advances: 'dip_invitation' | 'report'
  link_id         INTEGER,
  relationship_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(relationship_json)),
  decision_json   TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(decision_json)),
  created_gt      REAL NOT NULL,
  ready_gt        REAL NOT NULL,                  -- the earliest a courier can reach the player
  expires_gt      REAL NOT NULL,                  -- undelivered by then: expired; delivered and unanswered: ignored
  CHECK (sender_id <> recipient_id),
  CHECK (ready_gt >= created_gt AND expires_gt > ready_gt)
) STRICT;
CREATE UNIQUE INDEX courier_message_once ON courier_message(timeline_id, sender_id, reason_key);
CREATE INDEX courier_message_recipient ON courier_message(recipient_id, created_gt);

CREATE TABLE courier_message_change (
  change_id    INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  msg_id       INTEGER NOT NULL REFERENCES courier_message(msg_id),
  state        TEXT NOT NULL CHECK (state IN ('queued','dispatched','delivered','read','accepted','deferred','declined',
                                              'replied','met','missed','ignored','expired','failed','lost','withdrawn')),
  detail       TEXT NOT NULL DEFAULT '',          -- a written reply's stance, a retry count, a reason
  game_time    REAL NOT NULL
) STRICT;
CREATE INDEX courier_message_change_msg ON courier_message_change(msg_id, game_time);

CREATE VIEW v_courier_message_change AS
SELECT c.* FROM courier_message_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_courier_message AS
SELECT m.*,
       (SELECT x.state FROM v_courier_message_change x WHERE x.msg_id = m.msg_id
        ORDER BY x.game_time DESC, x.change_id DESC LIMIT 1) AS state,
       (SELECT x.game_time FROM v_courier_message_change x WHERE x.msg_id = m.msg_id
        ORDER BY x.game_time DESC, x.change_id DESC LIMIT 1) AS state_gt,
       (SELECT x.detail FROM v_courier_message_change x WHERE x.msg_id = m.msg_id
        ORDER BY x.game_time DESC, x.change_id DESC LIMIT 1) AS state_detail
FROM courier_message m JOIN v_timeline_scope s ON s.timeline_id = m.timeline_id AND m.created_gt <= s.cutoff_gt;

-- Every autonomous decision, including "decided not to write" (outcome held / suppressed / cooldown), with the
-- score and the factors, for the log and the report CLI. One row per sender, occasion and outcome.
CREATE TABLE courier_decision (
  decision_id  INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  sender_id    INTEGER NOT NULL REFERENCES npc(npc_id),
  reason_kind  TEXT NOT NULL,
  reason_key   TEXT NOT NULL,
  outcome      TEXT NOT NULL CHECK (outcome IN ('sent','held','suppressed','cooldown','unaware')),
  category     TEXT NOT NULL,
  score        REAL NOT NULL DEFAULT 0,
  factors_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(factors_json)),
  msg_id       INTEGER REFERENCES courier_message(msg_id),
  game_time    REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX courier_decision_once ON courier_decision(timeline_id, sender_id, reason_key, outcome);

CREATE VIEW v_courier_decision AS
SELECT d.* FROM courier_decision d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.game_time <= s.cutoff_gt;

-- One row per 6-hour period worked, so a period is decided exactly once on a timeline.
CREATE TABLE courier_tick (
  tick_id      INTEGER PRIMARY KEY,
  timeline_id  INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  period_gt    REAL NOT NULL,
  summary_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(summary_json)),
  game_time    REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX courier_tick_once ON courier_tick(timeline_id, period_gt);

CREATE VIEW v_courier_tick AS
SELECT t.* FROM courier_tick t JOIN v_timeline_scope s ON s.timeline_id = t.timeline_id AND t.game_time <= s.cutoff_gt;

CREATE TRIGGER courier_message_no_update BEFORE UPDATE ON courier_message BEGIN SELECT RAISE(ABORT,'courier_message is append-only'); END;
CREATE TRIGGER courier_message_change_no_update BEFORE UPDATE ON courier_message_change BEGIN SELECT RAISE(ABORT,'courier_message_change is append-only'); END;
CREATE TRIGGER courier_decision_no_update BEFORE UPDATE ON courier_decision BEGIN SELECT RAISE(ABORT,'courier_decision is append-only'); END;

INSERT INTO schema_version(version, note) VALUES (43, 'courier and autonomous summons');
