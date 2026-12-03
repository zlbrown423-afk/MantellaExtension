-- 038: autonomous information exchange, directives and reports (livingworld/intel/, plan doc
-- https://claude.ai/artifact/P1t7ZCkBS1H3Row14MVtZ1).
--
-- A directive is one action a seat holder proposes in answer to intelligence ("watch the Black-Briar warehouse",
-- "detain Hemming"). Its category (A act alone, B act when the conditions hold, C the player decides) comes from
-- intel/data/authority.json when it is proposed and is stored with it, so a later edit of the rules never rewrites
-- history. Its life is a chain of directive_change rows; the directive row never changes.
--
-- A report is one written summary a seat holder owes the player: which items, which directives, in which words.
-- It is delivered (report_delivery) when its author next speaks to the player, so nobody "remembers" telling the
-- player something they never said.

CREATE TABLE directive (
  directive_id   INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  net_key        TEXT NOT NULL,
  action         TEXT NOT NULL,                       -- key in intel/data/authority.json
  category       TEXT NOT NULL CHECK (category IN ('A','B','C')),
  target_id      INTEGER REFERENCES npc(npc_id),      -- the person it acts on, if any
  place          TEXT,                                -- the place it acts on, if any
  intel_id       INTEGER REFERENCES intel_item(intel_id),   -- the intelligence that caused it
  proposed_by    INTEGER REFERENCES npc(npc_id),
  proposer_seat  TEXT NOT NULL,
  assignee_id    INTEGER REFERENCES npc(npc_id),
  summary        TEXT NOT NULL,
  dedupe_key     TEXT NOT NULL,
  created_gt     REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX directive_once ON directive(timeline_id, net_key, dedupe_key);

CREATE VIEW v_directive AS
SELECT d.* FROM directive d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.created_gt <= s.cutoff_gt;

-- proposed -> authorized (A, or B with its conditions met, or C approved by the player) | pending_player (C) ->
-- assigned -> executed -> outcome_recorded; or declined / failed / expired / withdrawn. outcome_intel_id = the item
-- the work revealed (only ever a truth the game or an admin scenario recorded: offscreen work never invents).
CREATE TABLE directive_change (
  change_id        INTEGER PRIMARY KEY,
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  directive_id     INTEGER NOT NULL REFERENCES directive(directive_id),
  state            TEXT NOT NULL CHECK (state IN ('proposed','authorized','pending_player','declined','assigned',
                                                  'executed','outcome_recorded','failed','expired','withdrawn')),
  by_id            INTEGER REFERENCES npc(npc_id),
  simulated        INTEGER NOT NULL DEFAULT 0 CHECK (simulated IN (0,1)),
  outcome_intel_id INTEGER REFERENCES intel_item(intel_id),
  reason           TEXT NOT NULL DEFAULT '',
  game_time        REAL NOT NULL
) STRICT;
CREATE INDEX directive_change_d ON directive_change(directive_id, game_time);

CREATE VIEW v_directive_change AS
SELECT c.* FROM directive_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE TABLE report (
  report_id      INTEGER PRIMARY KEY,
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  net_key        TEXT NOT NULL,
  author_id      INTEGER NOT NULL REFERENCES npc(npc_id),
  author_seat    TEXT NOT NULL,
  recipient_id   INTEGER NOT NULL REFERENCES npc(npc_id),
  period_start   REAL NOT NULL,
  period_end     REAL NOT NULL,
  items_json     TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(items_json)),
  directives_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(directives_json)),
  text           TEXT NOT NULL,
  created_gt     REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX report_once ON report(timeline_id, net_key, author_id, recipient_id, period_start);

CREATE VIEW v_report AS
SELECT r.* FROM report r JOIN v_timeline_scope s ON s.timeline_id = r.timeline_id AND r.created_gt <= s.cutoff_gt;

CREATE TABLE report_delivery (
  report_id      INTEGER PRIMARY KEY REFERENCES report(report_id),
  timeline_id    INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  delivered_gt   REAL NOT NULL
) STRICT;

CREATE VIEW v_report_delivery AS
SELECT d.* FROM report_delivery d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.delivered_gt <= s.cutoff_gt;

-- A network's copies of its items (knowledge.intel_id) reach a holder's prompt only through intel/prompts.py, which
-- checks clearance and who else is listening; the plain-facts view used by recall leaves them out.
DROP VIEW v_known_facts;
CREATE VIEW v_known_facts AS
SELECT k.holder_id, h.display_name AS holder, s.display_name AS subject, k.topic, k.predicate, k.value,
       k.origin, t.display_name AS told_by, k.confidence, k.learned_gt, k.know_id,
       CASE
         WHEN k.origin = 'self' THEN 'My ' || k.predicate || ' is ' || k.value
         WHEN k.origin IN ('told','overheard','read','rumor')
           THEN t.display_name || ' ' || CASE k.origin WHEN 'told' THEN 'told me' WHEN 'rumor' THEN 'passed on a rumor' ELSE k.origin END
                || ' that ' || COALESCE(s.display_name, k.topic) || '''s ' || k.predicate || ' is ' || k.value
         WHEN k.origin = 'inferred' AND k.predicate LIKE 'belief:%'
           THEN 'I am convinced, though I have never proved it, that ' || COALESCE(s.display_name, k.topic) || '''s '
                || substr(k.predicate, 8) || ' is ' || k.value
         ELSE 'I know ' || COALESCE(s.display_name, k.topic) || '''s ' || k.predicate || ' is ' || k.value
       END AS prompt_line
FROM knowledge k
JOIN npc h ON h.npc_id = k.holder_id
LEFT JOIN npc s ON s.npc_id = k.subject_id
LEFT JOIN npc t ON t.npc_id = k.told_by_id
JOIN v_timeline_scope bs ON bs.timeline_id = k.timeline_id AND k.learned_gt <= bs.cutoff_gt
WHERE k.superseded_by IS NULL AND k.intel_id IS NULL;

CREATE TRIGGER directive_no_update BEFORE UPDATE ON directive BEGIN SELECT RAISE(ABORT,'directive is append-only'); END;
CREATE TRIGGER directive_change_no_update BEFORE UPDATE ON directive_change BEGIN SELECT RAISE(ABORT,'directive_change is append-only'); END;
CREATE TRIGGER report_no_update BEFORE UPDATE ON report BEGIN SELECT RAISE(ABORT,'report is append-only'); END;
CREATE TRIGGER report_delivery_no_update BEFORE UPDATE ON report_delivery BEGIN SELECT RAISE(ABORT,'report_delivery is append-only'); END;

INSERT INTO schema_version(version, note) VALUES (38, 'intel directives and reports');
