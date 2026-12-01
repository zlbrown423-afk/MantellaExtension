-- 033: evidence, investigations and findings (livingworld/evidence/, design doc TNTkKs9uLTTpaSHB4Dm3JQ).
--
-- A matter is one suspected offence by one or more suspects: the investigation file. An exhibit is one piece of
-- evidence entered into one matter, with a copy of the statement it rests on (so an NPC forgetting never removes
-- it) and pointers back to the rows it came from. An exhibit bears on single elements of the offence (what
-- happened, who did it, intent, responsibility), never on guilt as a whole. Corroboration and contradiction are
-- computed from independent roots (evidence/support.py), never stored.
--
-- Everything is append-only and on the save timeline: loading an older save hides matters, exhibits and findings
-- made after it, like every other change. The legal layer (law/, migration 034) reads these through the
-- evidence package and is the only writer of FORMALLY_CHARGED, ESTABLISHED_BY_AUTHORITY and DISMISSED.

CREATE TABLE matter (
  matter_id        INTEGER PRIMARY KEY,
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  offense_key      TEXT NOT NULL,                       -- law/data/offenses.json
  title            TEXT NOT NULL,                       -- "Intimidation of Indaryn"
  jurisdiction     TEXT,                                -- the hold: 'Whiterun', 'The Rift'
  location         TEXT,
  window_from_gt   REAL,                                -- when it is supposed to have happened
  window_to_gt     REAL,
  opened_from      TEXT NOT NULL CHECK (opened_from IN ('complaint','report','incident','player','official','admin')),
  opened_by_id     INTEGER REFERENCES npc(npc_id),
  origin_claim_id  INTEGER REFERENCES claim(claim_id),
  incident_event_id INTEGER REFERENCES world_event(event_id),   -- a guard incident (guard/incident.py)
  created_gt       REAL NOT NULL
) STRICT;
CREATE INDEX matter_incident ON matter(incident_event_id) WHERE incident_event_id IS NOT NULL;

CREATE TABLE matter_party (
  party_id         INTEGER PRIMARY KEY,
  matter_id        INTEGER NOT NULL REFERENCES matter(matter_id),
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  npc_id           INTEGER REFERENCES npc(npc_id),
  description      TEXT,                                -- someone off-screen or not yet known ("a guard named Thalia")
  role             TEXT NOT NULL CHECK (role IN ('suspect','victim','complainant','witness','investigator','official')),
  interest_note    TEXT NOT NULL DEFAULT '',            -- a stake in the outcome, said in words
  added_gt         REAL NOT NULL,
  CHECK (npc_id IS NOT NULL OR description IS NOT NULL)
) STRICT;
CREATE INDEX matter_party_matter ON matter_party(matter_id);
CREATE INDEX matter_party_npc ON matter_party(npc_id) WHERE npc_id IS NOT NULL;

-- The status log. The current status is the latest 'status' value on the active timeline.
CREATE TABLE matter_change (
  change_id        INTEGER PRIMARY KEY,
  matter_id        INTEGER NOT NULL REFERENCES matter(matter_id),
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  kind             TEXT NOT NULL CHECK (kind IN ('opened','investigating','review','extended','reopened','status')),
  status           TEXT NOT NULL CHECK (status IN ('UNVERIFIED','UNDER_INVESTIGATION','SUBSTANTIATED',
                                                   'INSUFFICIENT_EVIDENCE','FORMALLY_CHARGED',
                                                   'ESTABLISHED_BY_AUTHORITY','DISMISSED')),
  by_id            INTEGER REFERENCES npc(npc_id),
  authority        TEXT NOT NULL DEFAULT '',            -- the office or institution acting
  until_gt         REAL,                                -- budget end while under investigation
  cause_exhibit_id INTEGER,                             -- the exhibit that reopened it
  cause_ref        TEXT,                                -- the legal layer's case step, for its three statuses
  review_json      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(review_json)),
  reason           TEXT NOT NULL DEFAULT '',
  game_time        REAL NOT NULL
) STRICT;
CREATE INDEX matter_change_matter ON matter_change(matter_id, game_time);

CREATE TABLE exhibit (
  exhibit_id       INTEGER PRIMARY KEY,
  matter_id        INTEGER NOT NULL REFERENCES matter(matter_id),
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  class            TEXT NOT NULL CHECK (class IN ('RUMOR','UNVERIFIED_ALLEGATION','FIRSTHAND_TESTIMONY',
                                                  'SECONDHAND_TESTIMONY','PHYSICAL_EVIDENCE','DOCUMENTARY_EVIDENCE',
                                                  'FINANCIAL_RECORD','OFFICIAL_RECORD')),
  statement        TEXT NOT NULL,                       -- the words, copied: forgetting never removes them
  source_id        INTEGER REFERENCES npc(npc_id),      -- who gave it (a person), when a person did
  source_desc      TEXT,                                -- a document, an object, an office
  provenance       TEXT NOT NULL CHECK (provenance IN ('witnessed','participated','reported','inferred','document',
                                                       'record','object','unknown')),
  told_by_id       INTEGER REFERENCES npc(npc_id),
  root_key         TEXT NOT NULL,                       -- the original source: independence is decided on this
  root_known       INTEGER NOT NULL DEFAULT 1 CHECK (root_known IN (0,1)),
  event_id         INTEGER REFERENCES world_event(event_id),
  utt_id           INTEGER REFERENCES utterance(utt_id),
  know_id          INTEGER REFERENCES knowledge(know_id),
  claim_id         INTEGER REFERENCES claim(claim_id),
  ledger_entry_id  INTEGER REFERENCES ledger_entry(entry_id),
  diary_entry_id   INTEGER,
  location         TEXT,
  occurred_gt      REAL,
  acquired_gt      REAL NOT NULL,
  acquired_by_id   INTEGER REFERENCES npc(npc_id),
  acquisition      TEXT NOT NULL CHECK (acquisition IN ('interview','overheard','found','seized','handed_over',
                                                        'official_request','hearing','seed','admin')),
  confidence       REAL NOT NULL DEFAULT 1.0 CHECK (confidence BETWEEN 0 AND 1),
  conflict_json    TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(conflict_json)),
  game_verified    INTEGER NOT NULL DEFAULT 0 CHECK (game_verified IN (0,1)),
  proceeding_ref   TEXT                                 -- the legal layer's case, for testimony at a hearing
) STRICT;
CREATE INDEX exhibit_matter ON exhibit(matter_id, acquired_gt);
CREATE INDEX exhibit_root ON exhibit(root_key);

CREATE TABLE exhibit_bearing (
  exhibit_id       INTEGER NOT NULL REFERENCES exhibit(exhibit_id),
  element_key      TEXT NOT NULL,
  facet            TEXT NOT NULL CHECK (facet IN ('event','identity','intent','responsibility')),
  bearing          TEXT NOT NULL CHECK (bearing IN ('supports','contradicts')),
  weight           REAL NOT NULL CHECK (weight BETWEEN 0 AND 1),
  PRIMARY KEY (exhibit_id, element_key)
) STRICT;
CREATE INDEX exhibit_bearing_element ON exhibit_bearing(element_key);

-- Retractions and impeachment. Nothing is ever deleted; 'restored' undoes the latest change.
CREATE TABLE exhibit_change (
  change_id        INTEGER PRIMARY KEY,
  exhibit_id       INTEGER NOT NULL REFERENCES exhibit(exhibit_id),
  timeline_id      INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  kind             TEXT NOT NULL CHECK (kind IN ('retracted','impeached','found_fabricated','restored')),
  by_id            INTEGER REFERENCES npc(npc_id),
  utt_id           INTEGER REFERENCES utterance(utt_id),
  reason           TEXT NOT NULL DEFAULT '',
  game_time        REAL NOT NULL
) STRICT;
CREATE INDEX exhibit_change_exhibit ON exhibit_change(exhibit_id, game_time);

CREATE VIEW v_matter_row AS
SELECT m.* FROM matter m JOIN v_timeline_scope s ON s.timeline_id = m.timeline_id AND m.created_gt <= s.cutoff_gt;

CREATE VIEW v_matter_change AS
SELECT c.* FROM matter_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_matter AS
SELECT m.*,
       (SELECT c.status FROM v_matter_change c WHERE c.matter_id = m.matter_id
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS status,
       (SELECT c.until_gt FROM v_matter_change c WHERE c.matter_id = m.matter_id AND c.until_gt IS NOT NULL
        ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1) AS until_gt
FROM v_matter_row m;

CREATE VIEW v_matter_party AS
SELECT p.* FROM matter_party p JOIN v_timeline_scope s ON s.timeline_id = p.timeline_id AND p.added_gt <= s.cutoff_gt;

CREATE VIEW v_exhibit_change AS
SELECT c.* FROM exhibit_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

CREATE VIEW v_exhibit AS
SELECT e.*,
       COALESCE((SELECT c.kind FROM v_exhibit_change c WHERE c.exhibit_id = e.exhibit_id
                 ORDER BY c.game_time DESC, c.change_id DESC LIMIT 1), 'standing') AS standing
FROM exhibit e JOIN v_timeline_scope s ON s.timeline_id = e.timeline_id AND e.acquired_gt <= s.cutoff_gt;

CREATE TRIGGER matter_no_update BEFORE UPDATE ON matter BEGIN SELECT RAISE(ABORT, 'matter is append-only'); END;
CREATE TRIGGER matter_change_no_update BEFORE UPDATE ON matter_change BEGIN SELECT RAISE(ABORT, 'matter_change is append-only'); END;
CREATE TRIGGER exhibit_no_update BEFORE UPDATE ON exhibit BEGIN SELECT RAISE(ABORT, 'exhibit is append-only'); END;
CREATE TRIGGER exhibit_change_no_update BEFORE UPDATE ON exhibit_change BEGIN SELECT RAISE(ABORT, 'exhibit_change is append-only'); END;
CREATE TRIGGER exhibit_no_delete BEFORE DELETE ON exhibit BEGIN SELECT RAISE(ABORT, 'exhibit is append-only'); END;

-- E0: a seeded conviction (social/data/*.json "kind": "conviction") reads as the holder's belief, not as a fact.
-- The Riften seed's Maven line was written before seeds could say so; its predicate is marked here.
UPDATE knowledge SET predicate = 'belief:' || predicate
 WHERE origin = 'inferred' AND told_by_id IS NULL AND topic = 'the Thieves Guild' AND predicate = 'protection'
   AND value LIKE 'Maven Black-Briar%';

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
WHERE k.superseded_by IS NULL;

INSERT INTO schema_version(version, note) VALUES (33, 'evidence: matters, exhibits, element bearings, findings');
