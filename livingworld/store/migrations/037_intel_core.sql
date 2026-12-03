-- 037: autonomous information exchange, core (livingworld/intel/, plan doc https://claude.ai/artifact/P1t7ZCkBS1H3Row14MVtZ1).
--
-- An intelligence item is one assertion an organisation (a "network": Riften's guard, merchants, Wardens and court
-- around the player) tracks: the words once, where they came from, how secret they are and how far they are
-- verified. Who holds it, who told them and how sure they are stays in ``knowledge`` (one new column, intel_id),
-- so there is still one memory system. A route is one passing of an item from one person to another along the
-- network's reporting lines; a tick is one 6-hour period of the network's offscreen work.
--
-- Everything is append-only and on the save timeline: loading an older save hides later items, routes and ticks,
-- and one branch never sees another's. Duplicates are blocked by unique indexes, not only by code.

CREATE TABLE intel_item (
  intel_id        INTEGER PRIMARY KEY,
  timeline_id     INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  net_key         TEXT NOT NULL,                       -- 'riften' (intel/data/networks/riften.json)
  kind            TEXT NOT NULL CHECK (kind IN ('observation','statement','rumor','suspicion','finding')),
  topic           TEXT NOT NULL,                       -- security | crime | commerce | civic | politics | covert
  summary         TEXT NOT NULL,                       -- the assertion, copied: forgetting never removes it
  about_id        INTEGER REFERENCES npc(npc_id),      -- the person it is about, when it is about one
  place           TEXT,                                -- the place it is about ('the Black-Briar warehouse')
  location        TEXT,                                -- where it (supposedly) happened
  occurred_gt     REAL,                                -- when it (supposedly) happened
  truth_event_id  INTEGER REFERENCES world_event(event_id),   -- the game's record of what really happened, if any
  claim_id        INTEGER REFERENCES claim(claim_id),
  matter_id       INTEGER REFERENCES matter(matter_id),
  root_key        TEXT NOT NULL,                       -- the original source ('npc:12'); independence is decided on it
  root_known      INTEGER NOT NULL DEFAULT 1 CHECK (root_known IN (0,1)),
  simulated       INTEGER NOT NULL DEFAULT 0 CHECK (simulated IN (0,1)),   -- produced offscreen by the tick
  classification  TEXT NOT NULL DEFAULT 'internal' CHECK (classification IN ('public','internal','restricted','secret')),
  compartment     TEXT,                                -- 'covert': only the handler chain and the player
  priority        REAL NOT NULL DEFAULT 0.5 CHECK (priority BETWEEN 0 AND 1),
  dedupe_key      TEXT NOT NULL,
  created_by      INTEGER REFERENCES npc(npc_id),      -- the first holder in the network
  created_gt      REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX intel_item_once ON intel_item(timeline_id, net_key, dedupe_key);
CREATE INDEX intel_item_net ON intel_item(net_key, created_gt);

CREATE VIEW v_intel_item AS
SELECT i.* FROM intel_item i JOIN v_timeline_scope s ON s.timeline_id = i.timeline_id AND i.created_gt <= s.cutoff_gt;

-- The verification history. supported = a source with its own root_key backs it (repetition from the same root is
-- ignored); verified only with a basis the rules accept (a game record, a firsthand report in a real conversation, a
-- substantiated matter); compromised = heard by someone not cleared for it.
CREATE TABLE intel_change (
  change_id     INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  intel_id      INTEGER NOT NULL REFERENCES intel_item(intel_id),
  kind          TEXT NOT NULL CHECK (kind IN ('assessed','supported','verified','disputed','refuted','misleading',
                                              'compromised','closed')),
  root_key      TEXT,                                  -- for 'supported' / 'disputed': the backing source
  simulated     INTEGER NOT NULL DEFAULT 0 CHECK (simulated IN (0,1)),
  by_id         INTEGER REFERENCES npc(npc_id),
  basis_json    TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(basis_json)),
  reason        TEXT NOT NULL DEFAULT '',
  game_time     REAL NOT NULL
) STRICT;
CREATE INDEX intel_change_item ON intel_change(intel_id, game_time);

CREATE VIEW v_intel_change AS
SELECT c.* FROM intel_change c JOIN v_timeline_scope s ON s.timeline_id = c.timeline_id AND c.game_time <= s.cutoff_gt;

-- Each person's copy of an item is their own knowledge row.
ALTER TABLE knowledge ADD COLUMN intel_id INTEGER REFERENCES intel_item(intel_id);
CREATE INDEX know_intel ON knowledge(holder_id, intel_id) WHERE intel_id IS NOT NULL;

-- One passing of an item along the network. channel: in_person (same place, next tick), courier (another hold,
-- due_gt later), handler (a covert source through their handler), report (to the player: delivered when the
-- author speaks to them). Delivery is its own row (intel_delivery), so the route row never changes.
CREATE TABLE intel_route (
  route_id      INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  intel_id      INTEGER NOT NULL REFERENCES intel_item(intel_id),
  from_id       INTEGER NOT NULL REFERENCES npc(npc_id),
  to_id         INTEGER NOT NULL REFERENCES npc(npc_id),
  from_seat     TEXT NOT NULL,
  to_seat       TEXT NOT NULL,
  why           TEXT NOT NULL CHECK (why IN ('reports_to','briefs')),
  channel       TEXT NOT NULL CHECK (channel IN ('in_person','courier','handler','report')),
  sent_gt       REAL NOT NULL,
  due_gt        REAL NOT NULL,
  CHECK (from_id <> to_id)
) STRICT;
CREATE UNIQUE INDEX intel_route_once ON intel_route(timeline_id, intel_id, to_id);
CREATE INDEX intel_route_due ON intel_route(due_gt);

CREATE VIEW v_intel_route AS
SELECT r.* FROM intel_route r JOIN v_timeline_scope s ON s.timeline_id = r.timeline_id AND r.sent_gt <= s.cutoff_gt;

-- Delivery of a route: a separate append-only row (the route row itself never changes).
CREATE TABLE intel_delivery (
  route_id      INTEGER PRIMARY KEY REFERENCES intel_route(route_id),
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  know_id       INTEGER REFERENCES knowledge(know_id),
  delivered_gt  REAL NOT NULL
) STRICT;

CREATE VIEW v_intel_delivery AS
SELECT d.* FROM intel_delivery d JOIN v_timeline_scope s ON s.timeline_id = d.timeline_id AND d.delivered_gt <= s.cutoff_gt;

-- One row per network per 6-hour period, so a period is worked exactly once on a timeline.
CREATE TABLE intel_tick (
  tick_id       INTEGER PRIMARY KEY,
  timeline_id   INTEGER NOT NULL DEFAULT 1 REFERENCES timeline(timeline_id),
  net_key       TEXT NOT NULL,
  period_gt     REAL NOT NULL,                         -- start of the period, in game days
  summary_json  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(summary_json)),
  game_time     REAL NOT NULL
) STRICT;
CREATE UNIQUE INDEX intel_tick_once ON intel_tick(timeline_id, net_key, period_gt);

CREATE VIEW v_intel_tick AS
SELECT t.* FROM intel_tick t JOIN v_timeline_scope s ON s.timeline_id = t.timeline_id AND t.period_gt <= s.cutoff_gt;

CREATE TRIGGER intel_item_no_update BEFORE UPDATE ON intel_item BEGIN SELECT RAISE(ABORT,'intel_item is append-only'); END;
CREATE TRIGGER intel_change_no_update BEFORE UPDATE ON intel_change BEGIN SELECT RAISE(ABORT,'intel_change is append-only'); END;
CREATE TRIGGER intel_route_no_update BEFORE UPDATE ON intel_route BEGIN SELECT RAISE(ABORT,'intel_route is append-only'); END;
CREATE TRIGGER intel_delivery_no_update BEFORE UPDATE ON intel_delivery BEGIN SELECT RAISE(ABORT,'intel_delivery is append-only'); END;
CREATE TRIGGER intel_tick_no_update BEFORE UPDATE ON intel_tick BEGIN SELECT RAISE(ABORT,'intel_tick is append-only'); END;

INSERT INTO schema_version(version, note) VALUES (37, 'intel core: items, verification, routes, deliveries, ticks');
